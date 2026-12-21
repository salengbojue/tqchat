"""服务端启动入口：python -m app"""
import uvicorn

from .config import HOST, PORT
from .main_app import build_app


def main() -> None:
    app = build_app()
    print(f"[TQchat] 服务端 http://{HOST}:{PORT}  (接口文档: /docs)")
    uvicorn.run(app, host=HOST, port=PORT)


if __name__ == "__main__":
    main()
