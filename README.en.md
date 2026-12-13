# ai-gitgen — AI Commit Message / PR Draft Generator

A Python CLI that collects `git status` / `git diff`, makes a single call to the **Upstage `solar-pro3`** API, and
prints a commit message and PR draft (Why/What/How to Test) to the terminal. It only prints output — it does not
run `git push` or create a PR.

## Installation
Requires Python 3.10+, no external packages (standard library only).
```bash
git clone <this-repo> && cd ai-gitgen
```

## API Key Setup
```bash
export UPSTAGE_API_KEY="YOUR_KEY"   # AI_API_KEY is also recognized
```
Or, put a single line `UPSTAGE_API_KEY=YOUR_KEY` in `~/Desktop/.env` (or a `.env` in this folder), and it will be
read automatically (the environment variable takes priority). Do not put keys in code or the repository (`.env` is
`.gitignore`d).

## Usage
Run from the **root** of the Git project you want to analyze.
```bash
python /path/to/ai-gitgen/main.py commit
python /path/to/ai-gitgen/main.py pr --note "Added retry on login failure"
python main.py commit --safe-mode --temperature 0.2 --max-tokens 400
```
| Option | Default | Description |
|---|---|---|
| `--model` | `solar-pro3` | Only solar-pro3 is allowed (others are rejected) |
| `--temperature` | 0.3 | Lower = more consistent/conservative, higher = more varied |
| `--max-tokens` | 600 | Upper bound on output length (too small truncates it) |
| `--safe-mode` | off | Masks sensitive info + limits what diff is sent |
| `--max-files` / `--max-lines` | 10 / 200 | Caps on what's sent in safe-mode |
| `--note` | - | Context on the reason/requirements for the change |
| `--no-retry` | off | No regeneration on validation failure, only post-processing |

### Short Commands (optional)
```bash
ln -s "$PWD/main.py" ~/bin/gitgen        # gitgen commit / gitgen pr (draft output only)
ln -s "$PWD/ai_git.py" ~/bin/ai-gitgen   # ai-gitgen <any git command>
```
`ai-gitgen commit` generates a message, asks for `[y/N]` confirmation, then does `add -A` + a local commit;
`ai-gitgen pr` prints a draft; everything else (`status`, `diff`, `push`, …) is passed straight through to git.
`main.py` itself only prints a draft, per the assignment scope.

## Example Output
```
[INFO] Current branch: feature/commit-pr-generator
[INFO] Git status collected: 3 changed files detected
[INFO] Git diff collected: 128 lines
[INFO] Calling AI API... (1 call)
[INFO] AI API call count: 1
[DONE] Commit message generated

--- Commit Message ---
feat: Add automatic commit message generation based on Git changes

- main.py: collects git diff and passes it as AI input context
- Improved guidance message and error handling when the API key is not set
----------------------
```
```
--- PR Title ---
feat: Add automatic commit/PR generation feature

--- PR Body ---
## Why
- To reduce the time spent writing commit/PR descriptions and keep the format consistent
## What
- Collect git status/diff and pass it as AI context
- Add commit / pr commands
## How to Test
- export UPSTAGE_API_KEY="YOUR_KEY"
- python main.py pr
```
No changes: `[INFO] No changes detected. Exiting without generating anything.`
No key: `[ERROR] The UPSTAGE_API_KEY environment variable is not set.`

## How It Works
1. Collects `git status --porcelain`, `git diff HEAD` (or staged+unstaged if there's no HEAD) (exits if there are no changes)
2. Sends the system prompt (Conventional Commits/PR template rules) + status + diff + `--note` via REST (`/v1/chat/completions`)
3. **Validation**: commit title ≤72 chars (50 recommended), PR title ≤80 chars, PR body Why/What/How to Test each with ≥1 bullet
4. On a violation, **regenerates once** with feedback (2 attempts total), and if it still violates, post-processes it (truncates the title, fills in missing sections)
5. Errors (network/401·403 auth/429 rate limit/timeout) are printed with their cause

## Notes / Operations
- **Sensitive information**: a diff may contain keys, emails, phone numbers, national ID numbers, or secret keys.
  `--safe-mode` masks these with regex and sends at most 10 files/200 lines (anything beyond that is marked as
  truncated). Without it, the raw diff is sent to the external API.
- **Cost/call count**: 1 API call per run (up to 2 on regeneration), and the call count is printed in the log.
- **Model restriction**: only `solar-pro3` is used. **After 2027-04-01, all models become paid and execution is
  blocked** (`MODEL_FREE_UNTIL`).
- Generated output is not a final answer, so be sure to review it before applying it.

## Tests
```bash
pip install pytest && pytest -q tests
```
