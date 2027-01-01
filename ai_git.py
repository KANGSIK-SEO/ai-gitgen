#!/usr/bin/env python3
"""모든 git 명령어를 그대로 실행하되 commit/pr은 AI가 처리하는 래퍼.

사용법: ai-gitgen <git 명령어>

  ai-gitgen commit   -> AI가 메시지 생성 -> 확인(y) -> add -A + git commit
  ai-gitgen pr       -> AI가 PR 제목/본문 초안 출력
  ai-gitgen status / diff / log ...         -> 그대로 git 실행
  ai-gitgen push     -> git push 후 원격 main도 같은 커밋으로 갱신
  ai-gitgen commit -m "직접"                 -> 그대로 git 실행

과제 본체 main.py는 초안 출력 전용이다.
commit은 사용자 확인 후 로컬 커밋만 수행하며 push는 하지 않는다.
"""

import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import main as gen  # noqa: E402


def passthrough(argv):
    """받은 인자를 그대로 git에 넘겨 실행한다."""
    return subprocess.call(["git", *argv])


def _confirm(question: str) -> bool:
    """질문을 보여 주고 y를 입력했을 때만 True를 반환한다."""
    return input(question).strip().lower() == "y"


def ai_commit(ns):
    """AI 메시지를 보여 주고, y를 입력하면 모두 add한 뒤 커밋한다."""
    status, diff, branch = gen.collect_git()
    if not status.strip() and not diff.strip():
        gen.info("변경 사항이 없습니다. 커밋하지 않고 종료합니다.")
        return 0
    gen.info(
        f"Git status 수집 완료: {len(status.splitlines())}개 파일 변경 감지"
    )
    truncated = False
    if ns.safe_mode:
        diff, status = gen.mask(diff), gen.mask(status)
        diff, truncated = gen.limit_diff(diff, ns.max_files, ns.max_lines)
        gen.info("safe-mode 적용")
    gen.get_api_key()
    msg = gen.fix_commit(
        gen.generate("commit", status, diff, branch, ns, truncated)
    )
    print("\n--- Commit Message ---\n" + msg + "\n----------------------")
    if not _confirm("이 메시지로 모든 변경을 add 후 커밋할까요? [y/N] "):
        print("취소했습니다. (커밋 안 함)")
        return 0
    title, _, body = msg.partition("\n\n")
    cmd = ["git", "commit", "-m", title] + (["-m", body] if body else [])
    subprocess.check_call(["git", "add", "-A"])
    return subprocess.call(cmd)


SECRET_IGNORES = [
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "__pycache__/",
    ".venv/",
    "node_modules/",
    ".DS_Store",
]


def _add_secret_ignores():
    """.gitignore에 없는 제외 규칙(SECRET_IGNORES)을 덧붙인다."""
    gi = ".gitignore"
    have = []
    if os.path.exists(gi):
        with open(gi) as f:
            have = f.read().splitlines()
    add = [x for x in SECRET_IGNORES if x not in have]
    if add:
        with open(gi, "a") as f:
            f.write(("\n" if have else "") + "\n".join(add) + "\n")
        gen.info(
            f".gitignore에 민감/불필요 파일 제외 규칙 추가: {', '.join(add)}"
        )


def _commit_with_ai(files: list) -> bool:
    """스테이징된 파일을 AI 메시지로 커밋한다. 취소하면 False."""
    print(
        f"커밋 대상 {len(files)}개 파일 (앞 15개):\n  "
        + "\n  ".join(files[:15])
    )
    diff = gen.mask(
        subprocess.run(
            ["git", "diff", "--cached"], capture_output=True, text=True
        ).stdout
    )
    diff, trunc_ = gen.limit_diff(diff, gen.SAFE_MAX_FILES, gen.SAFE_MAX_LINES)
    status = "\n".join("A  " + f for f in files)
    args = argparse.Namespace(
        model=gen.ALLOWED_MODEL,
        temperature=0.3,
        max_tokens=600,
        note="",
        no_retry=False,
    )
    gen.get_api_key()
    msg = gen.fix_commit(
        gen.generate("commit", status, diff, "main", args, trunc_)
    )
    print("\n--- Commit Message ---\n" + msg + "\n----------------------")
    if not _confirm("이 메시지로 커밋할까요? [y/N] "):
        subprocess.call(["git", "reset", "-q"])
        print("취소했습니다.")
        return False
    title, _, body = msg.partition("\n\n")
    subprocess.check_call(
        ["git", "commit", "-q", "-m", title] + (["-m", body] if body else [])
    )
    return True


def box(argv):
    """폴더를 git 저장소로 만들어 커밋하고 GitHub에 올린다.

    사용법: ai-gitgen box [폴더] [--name 저장소명] [--public] [--local]
    순서: git init → AI 커밋 메시지 → 확인 → 커밋 → GitHub 저장소 생성+push.
    """
    p = argparse.ArgumentParser(prog="ai-gitgen box")
    p.add_argument("folder", nargs="?", default=".")
    p.add_argument("--name", default="")
    p.add_argument("--public", action="store_true", help="기본은 private")
    p.add_argument(
        "--local",
        action="store_true",
        help="GitHub 업로드 없이 로컬 커밋까지만",
    )
    ns = p.parse_args(argv)
    folder = os.path.abspath(os.path.expanduser(ns.folder))
    if not os.path.isdir(folder):
        gen.error(f"폴더가 없습니다: {folder}")
        return 1
    os.chdir(folder)
    if not os.path.isdir(".git"):
        subprocess.check_call(["git", "init", "-q", "-b", "main"])
        gen.info("git init 완료")
    _add_secret_ignores()
    subprocess.check_call(["git", "add", "-A"])
    files = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        capture_output=True,
        text=True,
    ).stdout.split("\n")
    files = [f for f in files if f]
    if not files:
        gen.info("커밋할 변경이 없습니다.")
    else:
        if not _commit_with_ai(files):
            return 0
    if ns.local:
        gen.done("로컬 커밋 완료 (GitHub 업로드 생략)")
        return 0
    name = ns.name or os.path.basename(folder)
    if not name.isascii():
        name = input(
            f"GitHub 저장소 이름(영문) 입력 ('{name}'은 한글이라 사용 불가): "
        ).strip()
    vis = "--public" if ns.public else "--private"
    if not _confirm(
        f"GitHub에 '{name}' ({vis[2:]}) 저장소를 만들고 push할까요? [y/N] "
    ):
        print("업로드 취소. 로컬 커밋만 되어 있습니다.")
        return 0
    return subprocess.call(
        [
            "gh",
            "repo",
            "create",
            name,
            vis,
            "--source",
            ".",
            "--remote",
            "origin",
            "--push",
        ]
    )


def push_and_sync_main():
    """Push한 뒤, 다른 브랜치라면 원격 main도 같은 커밋으로 맞춘다.

    fast-forward가 될 때만 갱신된다.
    """
    rc = subprocess.call(["git", "push"])
    if rc != 0:
        return rc
    cur = subprocess.run(
        ["git", "branch", "--show-current"], capture_output=True, text=True
    ).stdout.strip()
    if cur and cur != "main":
        gen.info(f"원격 main을 '{cur}' 최신 상태로 갱신합니다.")
        rc = subprocess.call(["git", "push", "origin", "HEAD:main"])
        if rc != 0:
            gen.error(
                "main 갱신 실패(main에 다른 커밋이 있음). `ai-gitgen pull "
                "origin main` 후 다시 push하세요."
            )
    return rc


def main():
    """첫 인자를 보고 box, push, AI 처리, git 위임 중 하나로 보낸다."""
    argv = sys.argv[1:]
    if argv and argv[0] == "box":
        try:
            return box(argv[1:])
        except gen.GenError as e:
            gen.error(str(e))
            return 1
    if argv == ["push"]:
        return push_and_sync_main()
    if not argv or argv[0] not in ("commit", "pr"):
        return passthrough(argv)
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("command")
    p.add_argument("--model", default=gen.ALLOWED_MODEL)
    p.add_argument("--temperature", type=float, default=0.3)
    p.add_argument("--max-tokens", type=int, default=600)
    p.add_argument("--safe-mode", action="store_true")
    p.add_argument("--max-files", type=int, default=gen.SAFE_MAX_FILES)
    p.add_argument("--max-lines", type=int, default=gen.SAFE_MAX_LINES)
    p.add_argument("--note", default="")
    p.add_argument("--no-retry", action="store_true")
    ns, rest = p.parse_known_args(argv)
    if rest:  # git 자체 옵션(-m, --amend 등)이 섞여 있으면 git에 위임
        return passthrough(argv)
    try:
        if ns.command == "pr":
            return gen.main(argv)
        gen.ensure_model_allowed(ns.model)
        return ai_commit(ns)
    except gen.GenError as e:
        gen.error(str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
