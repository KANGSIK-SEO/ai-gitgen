#!/usr/bin/env python3
"""AI 기반 Git 커밋 메시지 / PR 초안 생성기 (Upstage solar-pro3 전용).

git status / git diff 결과만 수집해 AI API를 1회 호출하고 초안을 출력한다.
git push, PR 생성 같은 원격 반영은 하지 않는다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

# ---- 모델 정책: solar-pro3 외 모델은 과금되므로 사용 금지 -------------------
ALLOWED_MODEL = "solar-pro3"
# 이후 모든 모델 무효
MODEL_FREE_UNTIL = datetime(2027, 4, 1, tzinfo=timezone.utc)
API_URL = "https://api.upstage.ai/v1/chat/completions"
KEY_ENVS = ("UPSTAGE_API_KEY", "AI_API_KEY")

COMMIT_TITLE_MAX = 72
COMMIT_TITLE_RECOMMENDED = 50
PR_TITLE_MAX = 80
PR_SECTIONS = ("Why", "What", "How to Test")

SAFE_MAX_FILES = 10
SAFE_MAX_LINES = 200

MASK_PATTERNS = [
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?"
            r"-----END [A-Z ]*PRIVATE KEY-----"
        ),
        "[MASKED_PRIVATE_KEY]",
    ),
    (
        re.compile(r"\b(?:sk|up|ghp|gho|ghs|xox[abp])[-_][A-Za-z0-9_\-]{16,}"),
        "[MASKED_API_KEY]",
    ),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[MASKED_AWS_KEY]"),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|secret|token|passwd|password)\b"
            r"(\s*[:=]\s*)(['\"]?)[^\s'\"]{6,}\3"
        ),
        r"\1\2[MASKED]",
    ),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[MASKED_EMAIL]"),
    (re.compile(r"\b01[016789][-\s]?\d{3,4}[-\s]?\d{4}\b"), "[MASKED_PHONE]"),
    (re.compile(r"\b\d{6}-[1-4]\d{6}\b"), "[MASKED_RRN]"),
]


class GenError(Exception):
    """사용자에게 이유를 알리고 끝내야 하는 오류."""


def info(msg):
    """진행 상황을 [INFO]로 출력한다."""
    print(f"[INFO] {msg}")


def done(msg):
    """완료 안내를 [DONE]으로 출력한다."""
    print(f"[DONE] {msg}")


def error(msg):
    """오류를 [ERROR]로 표준 오류(stderr)에 출력한다."""
    print(f"[ERROR] {msg}", file=sys.stderr)


# ---- Git ------------------------------------------------------------------
def run_git(*args: str) -> str:
    """받은 인자로 git을 실행해 출력을 반환한다. 실패하면 GenError."""
    try:
        r = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as e:
        raise GenError("git 명령을 찾을 수 없습니다. Git을 설치하세요.") from e
    if r.returncode != 0:
        raise GenError(f"git {' '.join(args)} 실패: {r.stderr.strip()}")
    return r.stdout


def collect_git():
    """현재 저장소의 (status, diff, 브랜치 이름)을 모은다.

    첫 커밋 전이면 HEAD가 없으므로 staged와 unstaged diff를 이어 붙인다.
    """
    if run_git("rev-parse", "--is-inside-work-tree").strip() != "true":
        raise GenError("Git 저장소가 아닙니다. 프로젝트 루트에서 실행하세요.")
    status = run_git("status", "--porcelain")
    has_head = (
        subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"], capture_output=True
        ).returncode
        == 0
    )
    diff = (
        run_git("diff", "HEAD")
        if has_head
        else run_git("diff", "--cached") + run_git("diff")
    )
    branch = run_git("branch", "--show-current").strip() or "(detached)"
    return status, diff, branch


# ---- 안전 모드 -------------------------------------------------------------
def mask(text: str) -> str:
    """비밀번호, API 키, 이메일, 전화번호 등을 가린다."""
    for pat, rep in MASK_PATTERNS:
        text = pat.sub(rep, text)
    return text


def limit_diff(diff: str, max_files: int, max_lines: int):
    """파일/줄 수 제한. (잘린 diff, 잘렸는지) 반환."""
    chunks = re.split(r"(?m)^(?=diff --git )", diff)
    chunks = [c for c in chunks if c]
    truncated = len(chunks) > max_files
    out, lines = [], 0
    for c in chunks[:max_files]:
        cl = c.splitlines()
        room = max_lines - lines
        if room <= 0:
            truncated = True
            break
        if len(cl) > room:
            cl, truncated = cl[:room], True
        out.append("\n".join(cl))
        lines += len(cl)
    return "\n".join(out), truncated


# ---- 프롬프트 --------------------------------------------------------------
COMMIT_SYSTEM = f"""너는 시니어 개발자다. 주어진 git status/diff로 커밋 메시지를 한국어로 작성한다.
규칙:
- 첫 줄: Conventional Commits 형식 '<type>: <제목>' (type: feat/fix/docs/refactor/test/chore). {COMMIT_TITLE_RECOMMENDED}자 이내 권장, 최대 {COMMIT_TITLE_MAX}자.
- 빈 줄 후 본문: 핵심 변경 1~3개를 '- ' 불릿으로, 변경된 파일/모듈을 1~3개 언급.
- diff에 없는 내용은 지어내지 않는다. 마크다운 코드펜스, 설명, 인사말 없이 커밋 메시지만 출력한다."""  # noqa: E501

PR_SYSTEM = f"""너는 시니어 개발자다. 주어진 git status/diff로 Pull Request 초안을 한국어로 작성한다.
출력 형식(정확히 준수, 다른 텍스트 금지):
TITLE: <{PR_TITLE_MAX}자 이내 1줄 제목>
BODY:
## Why
- ...
## What
- ...
## How to Test
- ...
규칙: 세 섹션 모두 최소 1개 '- ' 불릿. diff에 없는 내용은 지어내지 않는다. 코드펜스 금지."""  # noqa: E501


def build_user_prompt(status, diff, branch, note, truncated):
    """브랜치, status, 메모, diff를 한 프롬프트로 합친다."""
    parts = [
        f"현재 브랜치: {branch}",
        f"[git status --porcelain]\n{status.strip()}",
    ]
    if note:
        parts.append(f"[변경 이유/요구사항]\n{note}")
    parts.append(
        f"[git diff{' (일부만 전송됨)' if truncated else ''}]\n{diff}"
    )
    return "\n\n".join(parts)


# ---- API -------------------------------------------------------------------
def ensure_model_allowed(model: str):
    """무료 기간과 허용된 모델인지 확인한다. 아니면 GenError."""
    if datetime.now(timezone.utc) >= MODEL_FREE_UNTIL:
        raise GenError(
            "2027-04 이후에는 모든 모델이 유료이므로 "
            "실행이 차단됩니다(과금 방지)."
        )
    if model != ALLOWED_MODEL:
        raise GenError(
            f"'{model}' 모델은 과금될 수 있어 사용할 수 없습니다. "
            f"{ALLOWED_MODEL}만 허용됩니다."
        )


def load_dotenv():
    """스크립트 폴더 또는 ~/Desktop/.env에서 키를 읽는다.

    이미 설정된 환경변수가 우선한다.
    """
    paths = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
        os.path.expanduser("~/Desktop/.env"),
    ]
    for path in paths:
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if line.startswith(("UPSTAGE_API_KEY=", "AI_API_KEY=")):
                    k, v = line.split("=", 1)
                    if v.strip():
                        os.environ.setdefault(k, v.strip().strip("'\""))


def get_api_key() -> str:
    """환경변수에서 API 키를 찾는다. 없으면 GenError."""
    load_dotenv()
    for name in KEY_ENVS:
        v = os.environ.get(name, "").strip()
        if v:
            return v
    raise GenError(
        "UPSTAGE_API_KEY 환경변수가 설정되지 않았습니다.\n"
        '## 예) export UPSTAGE_API_KEY="YOUR_KEY"'
    )


def call_api(messages, model, temperature, max_tokens, timeout=120) -> str:
    """Upstage API를 한 번 호출해 답변 텍스트를 반환한다.

    네트워크, 인증, 형식 오류는 모두 GenError로 바꾼다.
    """
    ensure_model_allowed(model)
    key = get_api_key()
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
    ).encode()
    req = urllib.request.Request(
        API_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        hint = (
            " (인증 실패: API Key를 확인하세요)"
            if e.code in (401, 403)
            else " (요청 한도 초과: 잠시 후 재시도하세요)"
            if e.code == 429
            else ""
        )
        raise GenError(f"API 오류 HTTP {e.code}{hint}: {detail}") from e
    except urllib.error.URLError as e:
        raise GenError(f"네트워크 오류: {e.reason}") from e
    except TimeoutError as e:
        raise GenError("API 응답 시간 초과") from e
    except json.JSONDecodeError as e:
        raise GenError("API 응답을 해석할 수 없습니다.") from e
    try:
        return data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError) as e:
        raise GenError(f"예상치 못한 API 응답 형식: {str(data)[:200]}") from e


# ---- 검증 / 후처리 ----------------------------------------------------------
def strip_fence(text: str) -> str:
    """답변을 감싼 마크다운 코드펜스(```)를 벗긴다."""
    text = re.sub(r"^```\w*\n|\n```$", "", text.strip())
    return text.strip()


def validate_commit(msg: str) -> list[str]:
    """커밋 메시지의 문제 목록을 반환한다. 비어 있으면 통과."""
    problems = []
    title = msg.splitlines()[0] if msg.strip() else ""
    if not title:
        problems.append("커밋 제목이 없습니다")
    if len(title) > COMMIT_TITLE_MAX:
        problems.append(
            f"커밋 제목이 {len(title)}자로 {COMMIT_TITLE_MAX}자를 초과합니다"
        )
    return problems


def parse_pr(text: str):
    """답변에서 TITLE과 BODY 부분을 나눈다."""
    m = re.search(r"TITLE:\s*(.+)", text)
    title = m.group(1).strip() if m else ""
    b = re.search(r"BODY:\s*\n?([\s\S]*)", text)
    body = b.group(1).strip() if b else ""
    return title, body


def _find_section(body: str, sec: str):
    """본문에서 '## sec' 제목부터 다음 섹션 직전까지를 찾는다."""
    return re.search(
        rf"(?mi)^##\s*{re.escape(sec)}\s*$([\s\S]*?)(?=^##\s|\Z)", body
    )


def _has_bullet(text: str) -> bool:
    """내용이 있는 불릿(- 또는 *) 줄이 하나라도 있는지 확인한다."""
    return re.search(r"(?m)^\s*[-*]\s+\S", text) is not None


def validate_pr(title: str, body: str) -> list[str]:
    """PR 제목과 본문의 문제 목록을 반환한다. 비어 있으면 통과."""
    problems = []
    if not title or "\n" in title:
        problems.append("PR 제목은 1줄이어야 합니다")
    if len(title) > PR_TITLE_MAX:
        problems.append(
            f"PR 제목이 {len(title)}자로 {PR_TITLE_MAX}자를 초과합니다"
        )
    for sec in PR_SECTIONS:
        m = _find_section(body, sec)
        if not m:
            problems.append(f"'## {sec}' 섹션이 없습니다")
        elif not _has_bullet(m.group(1)):
            problems.append(f"'## {sec}' 섹션에 불릿이 없습니다")
    return problems


def trunc(s: str, n: int) -> str:
    """n자를 넘으면 잘라 내고 끝에 …를 붙인다."""
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def fix_commit(msg: str) -> str:
    """제목 길이와 빈 줄, 줄 끝 공백을 규칙에 맞게 고친다."""
    lines = [line.rstrip() for line in msg.splitlines()] or [""]
    title = trunc(lines[0], COMMIT_TITLE_MAX)
    body = "\n".join(lines[1:]).strip()
    return f"{title}\n\n{body}" if body else title


def fix_pr(title: str, body: str):
    """제목 길이를 맞추고 빠진 섹션과 불릿을 채운다."""
    title = trunc(
        title.splitlines()[0] if title else "chore: 변경 사항 정리",
        PR_TITLE_MAX,
    )
    for sec in PR_SECTIONS:
        m = _find_section(body, sec)
        if not m:
            body += f"\n\n## {sec}\n- (내용 보완 필요)"
        elif not _has_bullet(m.group(1)):
            body = body.replace(
                m.group(0), m.group(0).rstrip() + "\n- (내용 보완 필요)"
            )
    return title, body.strip()


# ---- 명령 ------------------------------------------------------------------
def generate(cmd, status, diff, branch, args, truncated):
    """AI로 초안을 만든다. 형식에 어긋나면 한 번만 다시 요청한다."""
    system = COMMIT_SYSTEM if cmd == "commit" else PR_SYSTEM
    messages = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": build_user_prompt(
                status, diff, branch, args.note, truncated
            ),
        },
    ]
    calls = 1
    info("AI API 요청 중... (호출 1회)")
    text = strip_fence(
        call_api(messages, args.model, args.temperature, args.max_tokens)
    )
    if cmd == "commit":
        problems = validate_commit(text)
    else:
        problems = validate_pr(*parse_pr(text))
    if problems and not args.no_retry:
        info(f"형식 위반 감지, 1회 재생성: {'; '.join(problems)}")
        messages += [
            {"role": "assistant", "content": text},
            {
                "role": "user",
                "content": "다음 문제를 고쳐 같은 형식으로 다시 출력하라: "
                + "; ".join(problems),
            },
        ]
        text = strip_fence(
            call_api(messages, args.model, args.temperature, args.max_tokens)
        )
        calls += 1
    info(f"AI API 호출 횟수: {calls}회")
    return text


def main(argv=None) -> int:
    """옵션을 읽고 초안을 만들어 출력한다. 종료 코드를 반환한다."""
    p = argparse.ArgumentParser(
        prog="main.py",
        description="AI 커밋 메시지/PR 초안 생성기 (solar-pro3 전용)",
    )
    p.add_argument("command", choices=["commit", "pr"])
    p.add_argument(
        "--model",
        default=ALLOWED_MODEL,
        help=f"기본/유일 허용: {ALLOWED_MODEL}",
    )
    p.add_argument("--temperature", type=float, default=0.3)
    p.add_argument("--max-tokens", type=int, default=600)
    p.add_argument(
        "--safe-mode",
        action="store_true",
        help="민감정보 마스킹 + diff 전송 제한",
    )
    p.add_argument("--max-files", type=int, default=SAFE_MAX_FILES)
    p.add_argument("--max-lines", type=int, default=SAFE_MAX_LINES)
    p.add_argument("--note", default="", help="변경 이유/요구사항 메모")
    p.add_argument(
        "--no-retry",
        action="store_true",
        help="검증 실패 시 재생성하지 않고 후처리만",
    )
    args = p.parse_args(argv)

    try:
        ensure_model_allowed(args.model)
        status, diff, branch = collect_git()
        if not status.strip() and not diff.strip():
            info("변경 사항이 없습니다. 생성하지 않고 종료합니다.")
            return 0
        info(f"현재 브랜치: {branch}")
        info(
            f"Git status 수집 완료: {len(status.splitlines())}개 "
            "파일 변경 감지"
        )
        info(f"Git diff 수집 완료: {len(diff.splitlines())}줄")
        truncated = False
        if args.safe_mode:
            diff = mask(diff)
            diff, truncated = limit_diff(diff, args.max_files, args.max_lines)
            status = mask(status)
            info(
                "safe-mode: 마스킹 적용, 최대 "
                f"{args.max_files}파일/{args.max_lines}줄"
                f"{' (일부 잘림)' if truncated else ''}"
            )
        get_api_key()
        text = generate(args.command, status, diff, branch, args, truncated)
    except GenError as e:
        error(str(e))
        return 1

    if args.command == "commit":
        msg = fix_commit(text)
        done("커밋 메시지 생성 완료")
        print("\n--- Commit Message ---\n" + msg + "\n----------------------")
    else:
        title, body = fix_pr(*parse_pr(text))
        done("PR 초안 생성 완료")
        print(
            "\n--- PR Title ---\n"
            + title
            + "\n\n--- PR Body ---\n"
            + body
            + "\n----------------"
        )
    print("※ AI 초안입니다. 반드시 검토 후 적용하세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
