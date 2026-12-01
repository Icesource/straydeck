#!/usr/bin/env python3
"""Context CLI talks to the sole serve owner. It never opens SQLite."""
import argparse
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request
import uuid


def main():
    parser = argparse.ArgumentParser(prog='stray context')
    subs = parser.add_subparsers(dest='action', required=True)
    search = subs.add_parser('search'); search.add_argument('query', nargs='?', default='')
    search.add_argument('--tag', action='append', default=[])
    search.add_argument('--applicable', action='store_true')
    search.add_argument('--project', default=os.getcwd())
    read = subs.add_parser('read'); read.add_argument('id')
    read.add_argument('--outline', action='store_true'); read.add_argument('--section', default='')
    put = subs.add_parser('put'); put.add_argument('--file', required=True)
    put.add_argument('--operation-id', default=str(uuid.uuid4()), help='重试同一保存时沿用此 ID')
    history = subs.add_parser('history'); history.add_argument('id')
    choose = subs.add_parser('choose'); choose.add_argument('id'); choose.add_argument('choice', choices=['auto','include','exclude'])
    sources = subs.add_parser('sources'); publish = subs.add_parser('publish')
    for sub in (search, read, put, history, choose, sources, publish):
        sub.add_argument('--json', action='store_true')
        sub.add_argument('--session', default=os.environ.get('STRAY_FORK_ID') or os.environ.get('CODEX_THREAD_ID') or os.environ.get('CLAUDE_CODE_SESSION_ID') or '')
    args = parser.parse_args()
    body = vars(args).copy(); body.pop('json')
    if args.action == 'put':
        body['rule'] = json.loads(Path(args.file).read_text()); body.pop('file')
    if args.action == 'search':
        body['action'] = 'list'; body['tags'] = body.pop('tag')
    if args.action == 'read':
        body['record'] = True
    if args.action == 'put':
        print('operation_id='+args.operation_id, file=sys.stderr)
    request = urllib.request.Request('http://127.0.0.1:'+os.environ.get('STRAY_PORT', '9876')+'/api/context',
                                     data=json.dumps(body, ensure_ascii=False).encode(), headers={'Content-Type':'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            value = json.load(response)
    except urllib.error.HTTPError as error:
        print(error.read().decode(), file=sys.stderr); return 1
    except (OSError, ValueError) as error:
        print('上下文请求失败：'+str(error), file=sys.stderr); return 1
    if args.json or 'body' not in value:
        print(json.dumps(value, ensure_ascii=False, indent=2))
    else:
        print(value['title']+'\n\n'+value['body'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
