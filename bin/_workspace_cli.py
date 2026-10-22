#!/usr/bin/env python3
"""Workspace CLI: an adapter to the current serve owner, never a second DB writer."""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def main():
    parser = argparse.ArgumentParser(prog="stray")
    sub = parser.add_subparsers(dest="area", required=True)
    workspace = sub.add_parser("workspace").add_subparsers(dest="action", required=True)
    repo = sub.add_parser("repo").add_subparsers(dest="action", required=True)
    show, attach, ensure = workspace.add_parser("show"), workspace.add_parser("attach"), repo.add_parser("ensure")
    add = repo.add_parser("add", help="登记并准备清单外的补充仓库")
    for command in (show, attach, ensure, add):
        command.add_argument("--card", default=os.environ.get("STRAY_CARD_ID") or
                             os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID"))
        command.add_argument("--json", action="store_true")
    attach.add_argument("--manifest")
    ensure.add_argument("repo", nargs="?")
    ensure.add_argument("--group")
    ensure.add_argument("--base", action="append", default=[], help="分支，或组内 repo=分支；可重复")
    ensure.add_argument("--allow-archived", action="store_true")
    add.add_argument("url", help="明确的 Git URL")
    add.add_argument("--base", help="没有来源副本时使用的明确远端分支")
    add.add_argument("--adopt", help="原地接入已有仓库；路径相对本卡工作区根目录")
    args = parser.parse_args()
    if not args.card:
        parser.error("请在 Stray 卡片中执行，或使用 --card 明确卡片；不会按 cwd 猜测")
    body = {"card": args.card}
    if args.action == "show":
        route = "/api/workspace?" + urllib.parse.urlencode(body)
        data = None
    elif args.action == "attach":
        route = "/api/workspace/attach"
        if args.manifest:
            body["manifest"] = os.path.abspath(args.manifest)
        data = json.dumps(body).encode()
    elif args.action == "add":
        route = "/api/workspace/add"
        body.update(url=args.url, base=args.base, adopt=args.adopt)
        data = json.dumps(body).encode()
    else:
        route = "/api/workspace/ensure"
        bases = {}
        for value in args.base:
            if "=" in value:
                key, branch = value.split("=", 1)
            elif args.repo:
                key, branch = args.repo, value
            else:
                parser.error("组内分支使用 --base repo=branch")
            bases[key] = branch
        body.update(repo=args.repo, group=args.group, bases=bases, allow_archived=args.allow_archived)
        data = json.dumps(body).encode()
    request = urllib.request.Request("http://127.0.0.1:" + os.environ.get("STRAY_PORT", "9876") + route,
                                     data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        result = json.load(error)
        print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"工作区请求失败：{error}", file=sys.stderr)
        return 1
    if args.json or not result.get("enabled"):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{result['name']} · {result['card_name']}\n{result['root']}")
        for row in result["repositories"]:
            state = row.get("git") or {}
            print(f"  {row['path']:<38} {row['state']:<10} "
                  f"{state.get('branch') or ''}  {state.get('changed_files', '—')} 个改动")
            if row.get("error") or state.get("error"):
                print("    " + (row.get("error") or state["error"]))
        if result.get("added_repo"):
            row = next(r for r in result["repositories"] if r["id"] == result["added_repo"])
            print(f"补充仓库：{row['id']}\n开发目录：{row['absolute_path']}")
        for row in result.get("unregistered", []):
            print(f"  未登记：{row['path']}（用 repo add <URL> --adopt <相对目录> 接入）")
        for error in result.get("discovery_errors", []):
            print("  目录检查：" + error)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
