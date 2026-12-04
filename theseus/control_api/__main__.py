"""python -m theseus.control_api --stack <name> --port <port> [--repo PATH]"""
import argparse
import os
from pathlib import Path

import uvicorn

from theseus.control_api.app import ControlAPI, make_app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stack", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--repo", default=None)
    ap.add_argument("--unix-socket", type=Path)
    a = ap.parse_args()
    app = make_app(ControlAPI(a.stack, a.repo))
    config = uvicorn.Config(app, host="127.0.0.1", port=a.port, log_level="info")
    server = uvicorn.Server(config)
    if a.unix_socket is None:
        server.run()
        return
    # Bind using a short relative name so long checkout paths fit sockaddr_un.
    with config.bind_socket() as local_socket:
        cwd = Path.cwd()
        os.chdir(a.unix_socket.parent)
        try:
            unix_socket = uvicorn.Config(app, uds=a.unix_socket.name).bind_socket()
        finally:
            os.chdir(cwd)
        with unix_socket:
            server.run(sockets=[local_socket, unix_socket])


if __name__ == "__main__":
    main()
