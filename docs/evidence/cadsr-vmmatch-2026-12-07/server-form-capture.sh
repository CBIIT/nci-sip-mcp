#!/usr/bin/env bash
# One fixed anonymous request; no alternative headers, origin, retry or larger capture.
set -eu
umask 077
out_root=${1:?Give the scratch evidence directory}
mode=${2:-prepare}
case "$mode" in
  prepare|capture) ;;
  *) printf 'Use prepare or capture.\n' >&2; exit 2 ;;
esac
out="$out_root/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$out"
printf '%s\n' '[{"name":"White"},{"name":"caucasian"},{"name":"other"},{"name":"Martian"}]' > "$out/request.json"
curl --version > "$out/client-version.txt"
date -u +%Y-%m-%dT%H:%M:%SZ > "$out/started.txt"
capture_exit=0
if [ "$mode" = capture ]; then
  # curl 8.4+ bounds streamed bodies even without Content-Length. --max-time is end to end.
  # -q disables personal curl configuration; no proxy, credentials, cookies or redirects.
  if curl -q --proxy '' --noproxy '*' --proto '=https' --max-redirs 0 \
    --max-time 45 --max-filesize 1048576 --retry 0 --silent \
    --header 'Accept: application/json' --header 'Content-Type: application/json' \
    --header 'matchType: Restricted' --header 'function: match' \
    --header 'User-Agent: NCI-SIP-fixed-capture/issue-688' \
    --data-binary "@$out/request.json" --output "$out/response.bin" --write-out '%{json}' \
    'https://cadsrapi-stage.cancer.gov/rad/vmMatch/v1/vmMatch' > "$out/curl-metrics.json" 2>/dev/null; then
    capture_exit=0
  else
    capture_exit=$?
  fi
fi
pdm run python - "$out" "$mode" "$capture_exit" "$0" <<'PY'
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

out, mode, exit_code, script = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), Path(sys.argv[4])
request = out / "request.json"
record = {
    "client": "fixed anonymous diagnostic capture, not a live MCP run",
    "clientVersion": (out / "client-version.txt").read_text().splitlines()[0],
    "scriptSha256": hashlib.sha256(script.read_bytes()).hexdigest(),
    "startedAt": (out / "started.txt").read_text().strip(),
    "recordedAt": datetime.now(UTC).isoformat(),
    "request": {
        "method": "POST",
        "url": "https://cadsrapi-stage.cancer.gov/rad/vmMatch/v1/vmMatch",
        "headers": {
            "Accept": "application/json", "Content-Type": "application/json",
            "matchType": "Restricted", "function": "match",
            "User-Agent": "NCI-SIP-fixed-capture/issue-688",
        },
        "body": json.loads(request.read_bytes()),
        "bodySha256": hashlib.sha256(request.read_bytes()).hexdigest(),
    },
    "bounds": {"endToEndSeconds": 45, "bodyBytes": 1048576, "automaticRetries": 0},
}
if mode == "prepare":
    record.update(state="blocked", missingInput="raw staging response; VPN-window capture not executed")
else:
    metrics_path = out / "curl-metrics.json"
    metrics = json.loads(metrics_path.read_bytes()) if metrics_path.stat().st_size else {}
    metrics_path.unlink()
    body = out / "response.bin"
    complete = exit_code == 0 and body.exists() and body.stat().st_size <= 1048576
    response = {"complete": complete, "transportExitCode": exit_code}
    if metrics.get("response_code", 0):
        response["status"] = metrics["response_code"]
    if metrics.get("content_type"):
        response["contentType"] = metrics["content_type"]
    if "time_total" in metrics:
        response["elapsedSeconds"] = metrics["time_total"]
    if body.exists():
        if not complete:
            partial = out / "response.partial.bin"
            body.rename(partial)
            body = partial
        response.update(bodyFile=body.name, bodyBytes=body.stat().st_size,
                        bodySha256=hashlib.sha256(body.read_bytes()).hexdigest())
    record.update(state="captured" if complete else "blocked", response=response)
    if not complete:
        record["missingInput"] = "complete bounded staging response; no attribution can be made from missing bytes"
path = out / "capture.json"
path.write_text(json.dumps(record, indent=2) + "\n")
print(json.dumps({"directory": str(out), "state": record["state"], "metadata": str(path)}))
PY
exit "$capture_exit"
