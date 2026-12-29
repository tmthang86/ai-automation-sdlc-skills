#!/usr/bin/env bash
set -euo pipefail

# Ownership-safe cross-machine installer for `tmthang86/ai-automation-sdlc-skills`.
#
# Safety guarantees:
#   - Validates ALL flags, skill names, targets, source files, and strict
#     ownership BEFORE cloning or modifying any destination.
#   - Symlink ownership requires exact canonical match to `${SKILLS_ROOT}/${s}`.
#   - Directory ownership requires exact marker content (`owner=ai-automation-sdlc-skills`
#     and `skill=${s}`) inside `.ai-automation-sdlc-skills-owner`.
#   - Refuses replacing/removing foreign directories unless `--force` is passed.
#   - Staged, backup-recoverable replacement for `--copy` mode.

ALL_SKILLS="sdlc-setup,lean-sdlc,zero-touch-qa,product-discovery-loop,virtual-customer-lab"
OWNER_MARKER=".ai-automation-sdlc-skills-owner"
REPO_URL="${AI_SDLC_SKILLS_REPO_URL:-https://github.com/tmthang86/ai-automation-sdlc-skills.git}"
MODE="symlink"
ACTION="install"
TARGETS="agents,claude"
SELECTED_SKILLS="${ALL_SKILLS}"
FORCE=0
DRY_RUN=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --symlink               Install via symlink (default; tracks git pull updates automatically)
  --copy                  Copy skill directories (staged & recoverable swap)
  --only LIST             Comma-separated subset of skills
                          Available: ${ALL_SKILLS}
  --targets LIST          Comma-separated targets: agents,claude,codex,gemini (default: agents,claude)
  --force                 Allow replacing or uninstalling existing unowned directories
  --uninstall             Remove owned installed skills from selected targets
  --dry-run               Print actions without modifying the filesystem
  -h, --help              Show this help
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --symlink) MODE="symlink"; shift ;;
    --copy) MODE="copy"; shift ;;
    --only)
      [ "$#" -ge 2 ] || { echo "Error: --only requires an argument" >&2; exit 2; }
      SELECTED_SKILLS="$2"; shift 2 ;;
    --targets)
      [ "$#" -ge 2 ] || { echo "Error: --targets requires an argument" >&2; exit 2; }
      TARGETS="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    --uninstall) ACTION="uninstall"; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

is_valid_skill() {
  case "$1" in
    sdlc-setup|lean-sdlc|zero-touch-qa|product-discovery-loop|virtual-customer-lab) return 0 ;;
    *) return 1 ;;
  esac
}

target_base_for() {
  case "$1" in
    agents) printf '%s\n' "${HOME}/.agents/skills" ;;
    claude) printf '%s\n' "${HOME}/.claude/skills" ;;
    codex)  printf '%s\n' "${HOME}/.codex/skills" ;;
    gemini) printf '%s\n' "${HOME}/.gemini/config/skills" ;;
    *) return 1 ;;
  esac
}

resolve_realpath() {
  python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
}

# 1. Validate ALL skills and targets upfront BEFORE cloning or modifying anything.
IFS=',' read -r -a RAW_SKILLS <<< "$SELECTED_SKILLS"
IFS=',' read -r -a RAW_TARGETS <<< "$TARGETS"

SKILLS=()
for raw_s in "${RAW_SKILLS[@]}"; do
  s="$(echo "$raw_s" | tr -d '[:space:]')"
  [ -n "$s" ] || continue
  if ! is_valid_skill "$s"; then
    echo "Error: unknown skill '$s' (available: ${ALL_SKILLS})" >&2
    exit 2
  fi
  SKILLS+=("$s")
done

TARGET_LIST=()
for raw_t in "${RAW_TARGETS[@]}"; do
  t="$(echo "$raw_t" | tr -d '[:space:]')"
  [ -n "$t" ] || continue
  if ! target_base_for "$t" >/dev/null; then
    echo "Error: unknown target '$t' (allowed: agents, claude, codex, gemini)" >&2
    exit 2
  fi
  TARGET_LIST+=("$t")
done

if [ "${#SKILLS[@]}" -eq 0 ] || [ "${#TARGET_LIST[@]}" -eq 0 ]; then
  echo "Error: at least one skill and one target must be specified" >&2
  exit 2
fi

# 2. Locate source repo (or clone for remote `curl | bash` usage).
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  SKILLS_ROOT="${SCRIPT_DIR}/skills"
else
  SKILLS_ROOT=""
fi

REMOTE_CLONE_NEEDED=0
if [ "$ACTION" = "install" ] && { [ -z "$SKILLS_ROOT" ] || [ ! -f "${SKILLS_ROOT}/sdlc-setup/SKILL.md" ]; }; then
  CLONE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/ai-automation-sdlc-skills"
  REMOTE_CLONE_NEEDED=1
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] Would clone/update ${REPO_URL} into ${CLONE_DIR}"
  else
    if [ -d "${CLONE_DIR}/.git" ]; then
      git -C "${CLONE_DIR}" pull --ff-only
    else
      mkdir -p "$(dirname "${CLONE_DIR}")"
      git clone "${REPO_URL}" "${CLONE_DIR}"
    fi
  fi
  SKILLS_ROOT="${CLONE_DIR}/skills"
elif [ "$ACTION" = "uninstall" ] && [ -z "$SKILLS_ROOT" ]; then
  SKILLS_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/ai-automation-sdlc-skills/skills"
fi

# 3. Verify every selected source skill exists (when not remote dry-run).
if [ "$ACTION" = "install" ] && ! { [ "$DRY_RUN" -eq 1 ] && [ "$REMOTE_CLONE_NEEDED" -eq 1 ]; }; then
  for s in "${SKILLS[@]}"; do
    if [ ! -f "${SKILLS_ROOT}/${s}/SKILL.md" ]; then
      echo "Error: source skill missing SKILL.md: ${SKILLS_ROOT}/${s}" >&2
      exit 1
    fi
  done
fi

is_owned_dest() {
  local dest="$1"
  local expected_src="$2"
  local skill_name="$3"

  if [ -L "$dest" ]; then
    [ -n "$expected_src" ] && [ -e "$expected_src" ] || return 1
    [ -e "$dest" ] || return 1
    [ "$(resolve_realpath "$dest")" = "$(resolve_realpath "$expected_src")" ]
    return $?
  fi

  if [ -d "$dest" ] && [ -f "${dest}/${OWNER_MARKER}" ]; then
    local expected_content
    expected_content="$(printf 'owner=ai-automation-sdlc-skills\nskill=%s' "$skill_name")"
    local actual_content
    actual_content="$(cat "${dest}/${OWNER_MARKER}" 2>/dev/null || true)"
    [ "$actual_content" = "$expected_content" ]
    return $?
  fi

  return 1
}

# 4. Pre-flight ownership & self-clobber check across ALL destinations before writing anything.
for t in "${TARGET_LIST[@]}"; do
  BASE="$(target_base_for "$t")"
  for s in "${SKILLS[@]}"; do
    DEST="${BASE}/${s}"
    SRC="${SKILLS_ROOT}/${s}"

    if [ -n "$SKILLS_ROOT" ] && [ -e "$DEST" ] && [ -e "$SRC" ]; then
      if [ ! -L "$DEST" ] && [ "$(resolve_realpath "$DEST")" = "$(resolve_realpath "$SRC")" ]; then
        echo "Error: refusing to modify ${DEST} because it resolves directly to source ${SRC}" >&2
        exit 1
      fi
    fi

    if [ -L "$DEST" ] || [ -e "$DEST" ]; then
      if ! is_owned_dest "$DEST" "$SRC" "$s"; then
        if [ "$FORCE" -ne 1 ]; then
          echo "Error: destination already exists and is not verified owned by ai-automation-sdlc-skills (${s}): ${DEST}" >&2
          echo "Re-run with --force to replace/remove it." >&2
          exit 1
        fi
      fi
    fi
  done
done

run_cmd() {
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] $*"
  else
    "$@"
  fi
}

# 5. Execute validated plan with recoverable swap for --copy.
for t in "${TARGET_LIST[@]}"; do
  BASE="$(target_base_for "$t")"
  for s in "${SKILLS[@]}"; do
    DEST="${BASE}/${s}"
    SRC="${SKILLS_ROOT}/${s}"

    if [ "$ACTION" = "uninstall" ]; then
      if [ -L "$DEST" ] || [ -e "$DEST" ]; then
        run_cmd rm -rf "$DEST"
        echo "Removed [${t}/${s}]: ${DEST}"
      else
        echo "Skip [${t}/${s}]: not installed"
      fi
      continue
    fi

    run_cmd mkdir -p "$BASE"
    if [ "$MODE" = "symlink" ]; then
      if [ -L "$DEST" ] || [ -e "$DEST" ]; then
        run_cmd rm -rf "$DEST"
      fi
      run_cmd ln -s "$SRC" "$DEST"
      echo "Linked [${t}/${s}]: ${DEST} -> ${SRC}"
    else
      STAGE="${BASE}/.${s}.stage.$$"
      BACKUP="${BASE}/.${s}.bak.$$"
      if [ "$DRY_RUN" -eq 1 ]; then
        echo "[dry-run] stage copy ${SRC} -> ${STAGE}, verify SKILL.md, recoverable swap -> ${DEST}"
      else
        rm -rf "$STAGE" "$BACKUP"
        cp -R "$SRC" "$STAGE"
        [ -f "${STAGE}/SKILL.md" ] || { rm -rf "$STAGE"; echo "Error: staged copy missing SKILL.md" >&2; exit 1; }
        printf 'owner=ai-automation-sdlc-skills\nskill=%s\n' "$s" > "${STAGE}/${OWNER_MARKER}"
        if [ -L "$DEST" ] || [ -e "$DEST" ]; then
          mv "$DEST" "$BACKUP"
        fi
        if mv "$STAGE" "$DEST"; then
          rm -rf "$BACKUP"
        else
          [ -e "$BACKUP" ] && mv "$BACKUP" "$DEST" || true
          rm -rf "$STAGE"
          echo "Error: failed to swap staged skill into ${DEST}" >&2
          exit 1
        fi
      fi
      echo "Copied [${t}/${s}]: ${DEST}"
    fi
  done
done

if [ "$ACTION" = "install" ]; then
  echo ""
  echo "Done! Installed (${MODE} mode): ${SKILLS[*]}"
  echo "Next: open ANY project in Antigravity, Claude Code, Codex CLI, or AgentDesk and say:"
  echo "  \"Run sdlc-setup for this project\""
fi
