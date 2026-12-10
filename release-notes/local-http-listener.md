# Local HTTP listener handover

## Changes for users

Local launchers can retain a listening TCP socket and pass it to the server through the
project-specific NCI_SIP_HTTP_FD setting, avoiding a released-port window between processes.
The local HTTP acceptance runner retains its endpoint across restarts and waits for the
child's HTTP health response before acknowledging startup. It also keeps the listener usable
when its launcher has closed standard input, by handing over a descriptor above the standard streams.

## Upgrade

Normal host and port binding remains the default. The optional descriptor handover supports
macOS and Linux local processes; it is not a Docker, systemd or launchd activation interface.
Launchers must pass an already listening descriptor and configure its matching host and port.

## Security

The server validates the inherited socket before serving, preserves authentication and
Host/Origin admission, and makes the descriptor non-inheritable. The launcher remains trusted;
the server cannot verify descriptor provenance.
