import io
import json
import logging
import os
import runpy
import select
import signal
import socket
import subprocess
import sys
import tempfile
import types
from contextlib import closing, contextmanager, nullcontext, redirect_stderr
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from index_cases import activate_sample, build_ids, inactive_build, open_test_index

from fakes import concept
from nci_sip_mcp import container_entry
from nci_sip_mcp.audit import JsonFormatter
from nci_sip_mcp.context import SentenceTransformersProvider
from nci_sip_mcp.invocation import IndexCompatibilityError, IndexStorageError, NoActiveIndexError
from test_server import ServerFixture


class ContainerTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.settings = replace(self.settings, http_require_index=True, transport="streamable-http")

    def index(self):
        activate_sample(self.local_index, [concept("C1")])

    def test_missing_required_index_is_rejected_without_creating_one(self):
        with self.assertRaises(NoActiveIndexError):
            container_entry.prepared_index(self.settings)
        self.assertFalse(self.local_index.store.path.exists())

    def test_an_unusable_store_is_named_as_the_cause_also_when_an_index_is_required(self):
        self.local_index.store.path.mkdir()
        settings = replace(self.settings, transport="streamable-http", http_require_index=True)
        with self.assertRaises(IndexStorageError):
            container_entry.prepared_index(settings)

    def test_an_index_without_an_active_build_is_rejected(self):
        inactive_build(self.local_index, [concept("C1")])
        with self.assertRaises(NoActiveIndexError):
            container_entry.prepared_index(self.settings)
        self.index()
        self.assertEqual(
            container_entry.prepared_index(self.settings).get_active_manifest().concept_count, 1
        )

    def test_startup_refuses_an_index_of_another_source(self):
        activate_sample(self.local_index, [concept("C1") | {"terminology": "other"}])

        with self.assertRaisesRegex(IndexCompatibilityError, "does not contain NCIt"):
            container_entry.prepared_index(self.settings)

    def test_an_index_built_for_another_model_stops_startup_naming_the_index(self):
        logging.disable(logging.NOTSET)
        self.index()
        wrong = replace(
            self.settings, embedding_provider="sentence-transformers", embedding_model="other"
        )
        with (
            patch.object(container_entry.Settings, "from_env", return_value=wrong),
            patch.object(container_entry, "configure_logging"),
            # The image has no cache for the other model: the index check must come first.
            patch(
                "nci_sip_mcp.context.SentenceTransformersProvider",
                side_effect=OSError("not cached"),
            ),
            patch.object(container_entry, "prepared_http") as serve,
            self.assertLogs("nci_sip_mcp.container_entry", level="ERROR") as logs,
        ):
            self.assertEqual(container_entry.main(), 1)
        serve.assert_not_called()
        records = [json.loads(JsonFormatter().format(record)) for record in logs.records]
        self.assertEqual(
            [(r["asset"], r["errorType"]) for r in records], [("index", "IndexCompatibilityError")]
        )

    def test_startup_names_missing_modes_when_the_index_is_required(self):
        logging.disable(logging.NOTSET)
        self.index()
        with (
            patch.object(container_entry.Settings, "from_env", return_value=self.settings),
            patch.object(container_entry, "configure_logging"),
            patch.dict(sys.modules, {"numpy": None}),
            # A startup regression must return to the assertion, not enter the HTTP loop.
            patch.object(
                container_entry, "prepared_http", return_value=nullcontext(lambda: None)
            ) as serve,
            self.assertLogs("nci_sip_mcp.container_entry", level="ERROR") as logs,
        ):
            self.assertEqual(container_entry.main(), 1)
        serve.assert_not_called()
        (record,) = [json.loads(JsonFormatter().format(record)) for record in logs.records]
        self.assertEqual(
            (record["asset"], record["errorType"], record["missingModes"]),
            ("index", "IndexSearchModesError", ["semantic", "hybrid"]),
        )

    def test_startup_reports_one_safe_asset_failure(self):
        logging.disable(logging.NOTSET)
        with (
            patch.object(container_entry.Settings, "from_env", return_value=self.settings),
            patch.object(container_entry, "configure_logging"),
            patch.object(container_entry, "prepared_index", side_effect=OSError("sensitive-token")),
            self.assertLogs("nci_sip_mcp.container_entry", level="ERROR") as logs,
        ):
            self.assertEqual(container_entry.main(), 1)
        records = [json.loads(JsonFormatter().format(record)) for record in logs.records]
        self.assertEqual(
            [(r["event"], r["asset"], r["errorType"]) for r in records],
            [("container_startup_failed", "index", "OSError")],
        )
        self.assertNotIn("sensitive-token", json.dumps(records))

    def test_http_serve_keeps_the_active_build(self):
        self.index()
        before = self.context.index.get_active_manifest()
        seen = []

        def serve(settings, context):
            seen.append((settings.transport, context.index.get_active_manifest()))
            return nullcontext(lambda: None)

        with (
            patch.object(container_entry.Settings, "from_env", return_value=self.settings),
            patch.object(container_entry, "prepared_http", side_effect=serve),
        ):
            self.assertEqual(container_entry.main(), 0)
        self.assertEqual(seen, [("streamable-http", before)])
        self.assertEqual(self.context.index.get_active_manifest(), before)

    def test_absent_local_model_fails_before_importing_the_embedding_library(self):
        absent = str(self.settings.data_dir / "absent-model")
        with (
            patch.dict(sys.modules, {"sentence_transformers": None}),
            self.assertRaisesRegex(FileNotFoundError, "external model"),
        ):
            SentenceTransformersProvider(absent, local_files_only=True)

    def test_cached_model_loads_offline_without_changing_manifest_identity(self):
        # A Hub cache folder is a commit snapshot; the revision is read from its name.
        cached = str(self.settings.data_dir / "snapshots" / ("a" * 40))
        Path(cached).mkdir(parents=True)
        (Path(cached) / "config.json").write_text("{}")  # a directory model is hashed, not empty

        class LocalModel:
            def __init__(self, name, *, local_files_only=False):
                if (name, local_files_only) != (cached, True):
                    raise OSError("Only the local cache is available")

            def encode(self, texts, *, normalize_embeddings, show_progress_bar):
                if show_progress_bar:
                    raise ValueError("Progress output is disabled")
                return [[len(text), int(normalize_embeddings)] for text in texts]

        def snapshot(name, *, local_files_only=False, cache_dir=None):
            if (name, local_files_only) != ("org/model", True):
                raise OSError("Network is unavailable")
            return cached

        modules = {
            "sentence_transformers": types.SimpleNamespace(SentenceTransformer=LocalModel),
            "huggingface_hub": types.SimpleNamespace(snapshot_download=snapshot),
        }
        with patch.dict(sys.modules, modules):
            provider = SentenceTransformersProvider("org/model", local_files_only=True)
            local = SentenceTransformersProvider(cached, local_files_only=True)
        self.assertEqual(
            (provider.model, [row.tolist() for row in provider.embed(["abc"])]),
            ("org/model", [[3.0, 1.0]]),
        )
        self.assertEqual([row.tolist() for row in local.embed(["ab"])], [[2.0, 1.0]])

    def test_bad_model_setting_names_the_variable_without_its_value(self):
        logging.disable(logging.NOTSET)
        error = ValueError("NCI_SIP_EMBEDDING_MODEL cannot be sensitive-token")
        with (
            patch.object(container_entry.Settings, "from_env", side_effect=error),
            patch.object(container_entry, "configure_logging"),
            self.assertLogs("nci_sip_mcp.container_entry", level="ERROR") as logs,
        ):
            self.assertEqual(container_entry.main(), 1)
        records = [json.loads(JsonFormatter().format(record)) for record in logs.records]
        self.assertEqual([r["parameter"] for r in records], ["NCI_SIP_EMBEDDING_MODEL"])
        self.assertNotIn("sensitive-token", json.dumps(records))

    def test_fatal_startup_diagnostic_survives_critical_verbosity(self):
        logging.disable(logging.NOTSET)
        settings = replace(self.settings, log_level="CRITICAL")
        output = io.StringIO()
        with (
            patch.object(logging.getLogger(), "handlers", []),
            redirect_stderr(output),
            patch.object(container_entry.Settings, "from_env", return_value=settings),
        ):
            self.assertEqual(container_entry.main(), 1)
        records = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(
            [(r["event"], r["asset"]) for r in records], [("container_startup_failed", "index")]
        )


class ContainerStopTest(ServerFixture):
    @contextmanager
    def child(self, script, pass_fds=(), **environment):
        with subprocess.Popen(  # noqa: S603 - this interpreter and a fixed script
            [sys.executable, "-c", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            pass_fds=pass_fds,
            env=os.environ
            | {
                "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
                "NCI_SIP_TRANSPORT": "streamable-http",
            }
            | environment,
        ) as child:
            try:
                yield child
            finally:
                child.kill()

    def test_a_stop_during_the_model_load_ends_the_start(self):
        # The kernel ignores a signal that PID 1 of a container does not handle; so does SIG_IGN.
        script = (
            "import signal, sys\n"
            "from nci_sip_mcp import container_entry\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "def load(*_, **__):\n"
            "    print('loading', flush=True)\n"
            "    sys.stdin.read()\n"
            "    raise SystemExit('The stopped start went on')\n"
            "container_entry.create_embedding_provider = load\n"
            "raise SystemExit(container_entry.main())\n"
        )
        with self.child(script) as child:
            loading, _, _ = select.select([child.stdout], [], [], 60)
            self.assertTrue(loading, "The child did not reach the model load")
            self.assertEqual(child.stdout.readline(), "loading\n")
            child.send_signal(signal.SIGTERM)
            _, errors = child.communicate(timeout=60)
        self.assertEqual((child.returncode, errors), (128 + signal.SIGTERM, ""))

    def test_a_stop_of_the_ready_server_keeps_the_status_of_the_signal(self):
        # Behind an init process the signal ends the process; PID 1 (SIG_IGN) returns normally.
        for action, status in (("SIG_DFL", -signal.SIGTERM), ("SIG_IGN", 0)):
            script = (
                "import signal\n"
                "from nci_sip_mcp import container_entry\n"
                f"signal.signal(signal.SIGTERM, signal.{action})\n"
                "raise SystemExit(container_entry.main())\n"
            )
            with (
                self.subTest(action=action),
                socket.create_server(("127.0.0.1", 0)) as listener,
                self.child(
                    script,
                    pass_fds=(listener.fileno(),),
                    NCI_SIP_EMBEDDING_PROVIDER="hashing",
                    NCI_SIP_HTTP_PORT=str(listener.getsockname()[1]),
                    NCI_SIP_HTTP_FD=str(listener.fileno()),
                ) as child,
            ):
                # The listener is open already, so the request waits for the server.
                with closing(HTTPConnection(*listener.getsockname(), timeout=60)) as connection:
                    connection.request("GET", "/health")
                    self.assertEqual(connection.getresponse().status, 200)
                child.send_signal(signal.SIGTERM)
                child.communicate(timeout=60)
                self.assertEqual(child.returncode, status)


class OfflineModel:
    def __init__(self, _name, *, local_files_only=False):
        if not local_files_only:
            raise OSError("Network loading is forbidden")

    def encode(self, texts, **_options):
        return [[len(text), 1] for text in texts]


@contextmanager
def fake_sentence_transformers(model, **submodules):
    """Replace only the requested model modules, restoring only those entries.

    `patch.dict(sys.modules, ...)` restores the whole mapping, which evicts any module first
    imported inside it (NumPy, imported by `embed`); a later import of NumPy then fails.
    """
    modules = {
        "sentence_transformers": types.SimpleNamespace(SentenceTransformer=model)
    } | submodules
    saved = {name: sys.modules.get(name) for name in modules}
    sys.modules.update(modules)
    try:
        yield
    finally:
        for name, module in saved.items():
            if module is None:
                del sys.modules[name]
            else:
                sys.modules[name] = module


class SmokeAssetModel(OfflineModel):
    def __init__(self, path=None, *, modules=None, local_files_only=False):
        if modules is None:
            super().__init__(path, local_files_only=local_files_only)

    def save(self, path):
        directory = Path(path)
        directory.mkdir()
        (directory / "config.json").write_text("{}")


class ContainerOfflineTest(ServerFixture):
    def test_prepare_script_writes_two_builds_and_a_searchable_active_index(self):
        repository = Path(__file__).resolve().parents[1]
        assets = self.settings.data_dir / "smoke-assets"
        assets.mkdir()
        mounts = {
            "/assets": assets,
            "/concept.json": repository / "acceptance/fixtures/recorded/evs/concepts/C3262.json",
            "/root-write-probe": assets / "missing-parent" / "probe",
        }
        with (
            fake_sentence_transformers(
                SmokeAssetModel,
                **{
                    "sentence_transformers.sentence_transformer.modules": types.SimpleNamespace(
                        BoW=tuple
                    ),
                },
            ),
            patch("pathlib.Path", new=lambda name: mounts.get(name, Path(name))),
            patch("os.geteuid", return_value=65532),
            patch("nci_sip_mcp.config.configure_logging"),
        ):
            runpy.run_path(str(repository / "container/smoke_assets.py"), run_name="__main__")

        index = open_test_index(assets / "data")
        manifest = index.get_active_manifest()
        builds = build_ids(index)
        self.assertEqual(len(builds), 2)
        self.assertIn(manifest.build_id, builds)
        self.assertEqual(set(json.loads((assets / "builds.json").read_text())), builds)
        written = json.loads((assets / "manifest.json").read_text())
        self.assertEqual(written["release_version"], manifest.releases[0].version)
        self.assertEqual(written["embedding_revision"], manifest.embedding.revision)
        self.assertEqual(
            index.get_record_snapshot("C3262").record.payload["raw"]["name"], "Neoplasm"
        )

    def model_directory(self):
        """An external model directory of its own: the data directory holds a live database."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        (path / "config.json").write_text("{}")
        (path / "weights.bin").write_bytes(b"w1")
        return path

    def test_startup_ignores_the_store_of_an_earlier_version_and_leaves_it_alone(self):
        old = self.settings.data_dir / "nci_si.sqlite3"
        old.write_bytes(b"schema 6")
        settings = replace(self.settings, transport="streamable-http", http_require_index=True)
        logging.disable(logging.NOTSET)
        with (
            patch.object(container_entry.Settings, "from_env", return_value=settings),
            patch.object(container_entry, "configure_logging"),
            patch.object(container_entry, "prepared_http", side_effect=AssertionError("No index")),
            self.assertLogs("nci_sip_mcp.container_entry", level="ERROR") as captured,
        ):
            self.assertEqual(container_entry.main(), 1)
        self.assertEqual(captured.records[0].structured["errorType"], "NoActiveIndexError")
        self.assertEqual(old.read_bytes(), b"schema 6")
        self.assertEqual([path.name for path in self.settings.data_dir.iterdir()], [old.name])

    def test_a_damaged_model_is_one_diagnostic_whatever_its_library_raises(self):
        settings = replace(
            self.settings,
            transport="streamable-http",
            embedding_provider="sentence-transformers",
            embedding_model=str(self.model_directory()),
        )
        logging.disable(logging.NOTSET)
        # Seen with the real libraries: cut weights raise a type whose only base is Exception,
        # a pooling module without its configuration raises TypeError.
        for error in (type("LibraryError", (Exception,), {}), TypeError):

            def damaged(_path, *, local_files_only, error=error):
                raise error(f"private-path {local_files_only}")

            with (
                self.subTest(error=error.__name__),
                fake_sentence_transformers(damaged),
                patch.object(container_entry.Settings, "from_env", return_value=settings),
                patch.object(container_entry, "configure_logging"),
                self.assertLogs("nci_sip_mcp.container_entry", level="ERROR") as logs,
            ):
                self.assertEqual(container_entry.main(), 1)
                (record,) = [json.loads(JsonFormatter().format(r)) for r in logs.records]
                self.assertEqual(
                    (record["event"], record["asset"]), ("container_startup_failed", "model")
                )
                self.assertNotIn("private-path", json.dumps(record))

    def test_startup_serves_an_external_model_with_network_loading_disabled(self):
        settings = replace(
            self.settings,
            transport="streamable-http",
            http_require_index=True,
            embedding_provider="sentence-transformers",
            embedding_model=str(self.model_directory()),
        )
        served = []

        def serve(_settings, context):
            served.append([row.tolist() for row in context.embedding_provider.embed(["abc"])])
            return nullcontext(lambda: None)

        with fake_sentence_transformers(OfflineModel):
            provider = SentenceTransformersProvider(settings.embedding_model, local_files_only=True)
            activate_sample(open_test_index(self.settings.data_dir, provider), [concept("C1")])
            before = self.context.index.get_active_manifest()
            for spelling in ("sentence-transformers", " Sentence-Transformers "):
                spelled = replace(settings, embedding_provider=spelling)
                with (
                    self.subTest(spelling=spelling),
                    patch.object(container_entry.Settings, "from_env", return_value=spelled),
                    patch.object(container_entry, "prepared_http", serve),
                ):
                    self.assertEqual(container_entry.main(), 0)
        self.assertEqual(served, [[[3.0, 1.0]]] * 2)
        self.assertEqual(self.context.index.get_active_manifest(), before)

    def test_startup_refuses_a_model_directory_that_changed_since_the_index_was_built(self):
        model = self.model_directory()
        settings = replace(
            self.settings,
            transport="streamable-http",
            http_require_index=True,
            embedding_provider="sentence-transformers",
            embedding_model=str(model),
        )
        logging.disable(logging.NOTSET)
        with fake_sentence_transformers(OfflineModel):
            provider = SentenceTransformersProvider(str(model), local_files_only=True)
        activate_sample(open_test_index(self.settings.data_dir, provider), [concept("C1")])
        served = []
        with (
            fake_sentence_transformers(OfflineModel),
            patch.object(container_entry.Settings, "from_env", return_value=settings),
            patch.object(container_entry, "configure_logging"),
            patch.object(
                container_entry,
                "prepared_http",
                lambda *_: nullcontext(lambda: served.append("served")),
            ),
        ):
            self.assertEqual((container_entry.main(), served), (0, ["served"]))
            (model / "weights.bin").write_bytes(b"w2")
            with self.assertLogs("nci_sip_mcp.container_entry", level="ERROR") as startup:
                code = container_entry.main()
        self.assertEqual((code, served), (1, ["served"]))
        self.assertEqual(
            [
                (r.structured["event"], r.structured["asset"], r.structured["errorType"])
                for r in startup.records
            ],
            [("container_startup_failed", "index", "IndexModelRevisionError")],
        )
