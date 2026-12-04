import argparse

import uvicorn

from .app import create_app
from .config import ROOT, Settings


def main():
    parser = argparse.ArgumentParser(description='XunHub 本地重要消息收件箱')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data-dir', default=str(ROOT / 'data'))
    parser.add_argument('--config', default=None)
    args = parser.parse_args()
    uvicorn.run(create_app(args.data_dir, Settings.load(args.config)), host='127.0.0.1', port=args.port,
                access_log=False)


if __name__ == '__main__':
    main()
