"""A real child HTTP responder for tests of local process ownership and readiness."""

SERVES_HEALTH = """
import os, socket
from http.server import BaseHTTPRequestHandler, HTTPServer

gate_fd = os.environ.get('TEST_HEALTH_GATE')
gate = socket.socket(fileno=int(gate_fd)) if gate_fd else None

class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        global gate
        if gate is not None:
            control, gate = gate, None
            control.sendall(b'R')
            control.recv(1)
            control.sendall(b'H')
        body = b'{"status":"ok"}'
        try:
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass

with HTTPServer(('127.0.0.1', int(os.environ['NCI_SIP_HTTP_PORT'])),
                Health, bind_and_activate=False) as server:
    server.socket.close()
    server.socket = socket.socket(fileno=int(os.environ['NCI_SIP_HTTP_FD']))
    server.serve_forever()
"""

WAITS_FOR_SIGNAL = "import signal; signal.pause()"
