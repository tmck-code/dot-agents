#!/bin/bash
# Symlink the agent config trees for one OS into their home locations.
#
#   ./deploy.sh linux          # installs home/general + home/linux
#   ./deploy.sh osx            # installs home/general + home/osx
#   CLAUDE_CONFIG_DIR=~/.claude.personal ./deploy.sh osx
#
# Files are symlinked (not copied), so edits in this repo take effect
# immediately. Layout mirrors the destination tree:
#   home/<os>/.claude/<path>             ->  $CLAUDE_CONFIG_DIR/<path>
#   home/<os>/.agents/<path>             ->  $AGENTS_DIR/<path>
#   home/<os>/.config/opencode/<path>    ->  $HOME/.config/opencode/<path>
#
# Skills live under home/general/.agents/skills and are deployed to
# $AGENTS_DIR/skills (default ~/.agents/skills), which DSH and OpenCode read
# natively. Claude Code only reads $CLAUDE_CONFIG_DIR/skills, so each skill is
# also linked there.
#
# Shared config lives in home/general; only genuinely OS-specific files live in
# home/linux or home/osx. Caches and scratch dirs are never installed, and stale
# symlinks that point into this repo or $AGENTS_DIR are pruned after each install.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLAUDE_CONFIG_DIR="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
CLAUDE_CONFIG_DIR="${CLAUDE_CONFIG_DIR%/}"
# Shared agent config root. Must be absolute; OpenCode hardcodes ~/.agents.
AGENTS_DIR="${AGENTS_DIR:-$HOME/.agents}"
AGENTS_DIR="${AGENTS_DIR%/}"

# Map a repo-relative path (under home/<os>/) to its install destination.
function dest_for() {
  case "$1" in
    .claude )    echo "$CLAUDE_CONFIG_DIR" ;;
    .claude/* )  echo "${CLAUDE_CONFIG_DIR}/${1#.claude/}" ;;
    .agents )    echo "$AGENTS_DIR" ;;
    .agents/* )  echo "${AGENTS_DIR}/${1#.agents/}" ;;
    * )          echo "$HOME/$1" ;;
  esac
}

# Never install generated caches or agent scratch.
function skip_path() {
  case "/$1/" in
    */__pycache__/*|*/.pytest_cache/*|*/.ruff_cache/*|*/.scratch/*|*/.git/*|*/node_modules/*) return 0 ;;
  esac
  case "$1" in
    *.pyc|*.pyo|*.DS_Store) return 0 ;;
  esac
  return 1
}

# A managed top-level directory that is a symlink into this repo would make the
# per-file install below write links back into the repo source tree. Replace it
# with a real directory; the install loop repopulates it.
function ensure_real_dir() {
  local dir=$1
  [[ -L "$dir" ]] || return 0
  local target
  target=$(cd "$dir" 2>/dev/null && pwd -P) || return 0
  case "$target" in
    "$REPO_ROOT"/*)
      echo "-- replacing directory symlink $dir -> $target"
      rm -f "$dir"
      mkdir -p "$dir"
      ;;
  esac
}

# True when every entry under PATH is either a symlink into this repo or an
# ignorable cache; used to tell a deploy-owned link farm from real user data.
function path_is_managed() {
  local path=$1 entry rel target
  while IFS= read -r -d '' entry; do
    rel="${entry#"$path"/}"
    skip_path "$rel" && continue
    if [[ -L "$entry" ]]; then
      target=$(readlink "$entry") || return 1
      case "$target" in
        "$REPO_ROOT"/home/*) ;;
        *) return 1 ;;
      esac
    elif [[ ! -d "$entry" ]]; then
      return 1
    else
      path_is_managed "$entry" || return 1
    fi
  done < <(find "$path" -mindepth 1 -print0 2>/dev/null)
  return 0
}

# Move real files and directories out of an old link farm into the shared skill
# copy, so generated state (for example agent-graph's sessions/) survives the
# switch from a real directory to a symlink. Returns non-zero on a collision.
function move_unmanaged_into() {
  local dest=$1 shared=$2 entry name target
  while IFS= read -r -d '' entry; do
    name=$(basename "$entry")
    skip_path "$name" && continue
    if [[ -L "$entry" ]]; then
      target=$(readlink "$entry") || return 1
      case "$target" in
        "$REPO_ROOT"/home/*) continue ;;
        *) return 1 ;;
      esac
    elif [[ -d "$entry" ]] && path_is_managed "$entry"; then
      continue
    fi
    if [[ -e "$shared/$name" ]]; then
      echo "-- cannot migrate $dest: $shared/$name already exists" >&2
      return 1
    fi
    echo "-- moving $entry -> $shared/$name"
    mv -- "$entry" "$shared/$name"
  done < <(find "$dest" -mindepth 1 -maxdepth 1 -print0 2>/dev/null)
  return 0
}

# Replace a directory that an older deploy created in
# $CLAUDE_CONFIG_DIR/skills (a real directory holding file-level symlinks into
# this repo) with a single link to the shared copy in $AGENTS_DIR. Real files
# are moved into the shared copy first; anything that cannot be moved safely is
# left alone.
function replace_managed_skill_dir() {
  local dest=$1 shared=$2
  [[ -d "$dest" && ! -L "$dest" ]] || return 0
  if ! path_is_managed "$dest"; then
    move_unmanaged_into "$dest" "$shared" || return 0
  fi
  echo "-- migrating $dest to a shared-skill link"
  rm -rf -- "$dest"
}

# Mirror every skill in $AGENTS_DIR/skills into $CLAUDE_CONFIG_DIR/skills for
# Claude Code. DSH and OpenCode read the .agents copy directly.
function link_shared_skills() {
  local root="$AGENTS_DIR/skills"
  local dest_root="$CLAUDE_CONFIG_DIR/skills"
  [[ -d "$root" ]] || return 0
  mkdir -p "$dest_root"
  # A whole-directory link already achieves the mirror; do not link inside it.
  if [[ -L "$dest_root" ]] \
     && [[ "$(cd "$dest_root" && pwd -P)" == "$(cd "$root" && pwd -P)" ]]; then
    return 0
  fi
  local src name dest
  while IFS= read -r -d '' src; do
    name=$(basename "$src")
    [[ "$name" == .* ]] && continue
    dest="$dest_root/$name"
    # DSH-only skills opt out of the Claude mirror, where a same-named command
    # may already own the slash name.
    if [[ -e "$src/.no-claude-mirror" ]]; then
      [[ -L "$dest" ]] && rm -f -- "$dest"
      continue
    fi
    if [[ -d "$dest" && ! -L "$dest" ]]; then
      replace_managed_skill_dir "$dest" "$src"
    fi
    if [[ -e "$dest" && ! -L "$dest" ]]; then
      echo "-- keeping $dest (not managed by this repo)"
      continue
    fi
    ln -sfn "$src" "$dest"
  done < <(find "$root" -mindepth 1 -maxdepth 1 -print0 2>/dev/null)
}

function install_homedir() {
  local os=$1
  local root="$REPO_ROOT/home/$os"
  echo "- Installing $os agent dotfiles"

  local sub
  for sub in agents commands hooks scripts skills; do
    ensure_real_dir "$CLAUDE_CONFIG_DIR/$sub"
  done
  ensure_real_dir "$AGENTS_DIR/skills"
  ensure_real_dir "$HOME/.config/opencode"

  while IFS= read -r -d '' src; do
    local rel="${src#"$root"/}"
    skip_path "$rel" && continue
    local dest; dest=$(dest_for "$rel")
    local parent; parent=$(dirname "$dest")
    mkdir -p "$parent"
    # A nested directory symlink (e.g. skills/skill-overseer -> repo/.../skill-overseer)
    # already exposes the source at the destination. Never write a link back into
    # the repo from behind such a symlink.
    local parent_real
    parent_real=$(cd "$parent" 2>/dev/null && pwd -P) || parent_real=
    case "$parent_real" in
      "$REPO_ROOT"/*)
        if [[ ! -e "$dest" ]]; then
          echo "-- skipping $dest (destination directory symlinks into repo)"
        fi
        continue
        ;;
    esac
    # A file-level symlink already pointing at the source is a no-op; `ln`
    # would otherwise report "are the same file".
    if [[ -e "$dest" && "$dest" -ef "$src" ]]; then
      continue
    fi
    # ~/.agents is shared with other skill installers. The repo wins for names
    # it deploys, but say so when replacing something we did not create.
    if [[ "$dest" == "$AGENTS_DIR"/* ]]; then
      if [[ -e "$dest" && ! -L "$dest" ]]; then
        echo "-- replacing $dest (not created by this repo)"
      elif [[ -L "$dest" ]]; then
        local existing
        existing=$(readlink "$dest")
        case "$existing" in
          "$REPO_ROOT"/home/*) ;;
          *) echo "-- replacing $dest (previously linked to $existing)" ;;
        esac
      fi
    fi
    ln -svfn "$src" "$dest"
  done < <(find "$root" -type f -print0)
}

# Remove symlinks in the managed destinations that point into this repo and no
# longer resolve (a moved or deleted source file). User-managed links elsewhere
# are left alone.
function prune_stale() {
  local dirs=("$CLAUDE_CONFIG_DIR")
  local sub
  for sub in agents commands hooks scripts skills; do
    [[ -d "$CLAUDE_CONFIG_DIR/$sub" ]] && dirs+=("$CLAUDE_CONFIG_DIR/$sub")
  done
  [[ -d "$AGENTS_DIR/skills" ]] && dirs+=("$AGENTS_DIR/skills")
  [[ -d "$HOME/.config/opencode" ]] && dirs+=("$HOME/.config/opencode")

  local dir link target
  for dir in "${dirs[@]}"; do
    if [[ "$dir" == "$CLAUDE_CONFIG_DIR" ]]; then
      find "$dir" -maxdepth 1 -type l -print0 2>/dev/null
    else
      find "$dir" -type l -print0 2>/dev/null
    fi
  done | while IFS= read -r -d '' link; do
    target=$(readlink "$link") || continue
    case "$target" in
      "$REPO_ROOT"/home/*|"$AGENTS_DIR"/*)
        if [[ ! -e "$link" ]]; then
          echo "-- removing stale link $link"
          rm -f "$link"
        fi
        ;;
    esac
  done
}

case ${1:-} in
  linux|osx )
    install_homedir general
    install_homedir "$1"
    link_shared_skills
    prune_stale
    git -C "$REPO_ROOT" config core.hooksPath .githooks
    ;;
  * ) echo "usage: $0 linux|osx" ; exit 1 ;;
esac
