"""python -m theseus.control_api --stack <name> --port <port> [--repo PATH]"""
import argparse

import uvicorn

from theseus.control_api.app import ControlAPI, make_app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stack", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--repo", default=None)
    a = ap.parse_args()
    app = make_app(ControlAPI(a.stack, a.repo))
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="info")


if __name__ == "__main__":
    main()
