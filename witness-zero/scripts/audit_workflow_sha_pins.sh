#!/usr/bin/env bash
# Audit script: fails closed if any GitHub Actions workflow uses: line
# (step-level `- uses:` or job-level `uses:`) lacks a 40-char lowercase
# hex commit SHA pin, has placeholder tokens, or lacks a version comment
# with a leading `v` (e.g. `# v4.2.2`). docker:// images must be pinned
# by sha256 digest. Local ./ actions are allowed (their code is in-repo
# and covered by the module manifest, not by this audit).
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
WORKFLOW_DIR="${WORKFLOW_DIR:-${REPO_ROOT}/.github/workflows}"

has_placeholder_token() {
  local value="$1"
  local angle_re='<[^>]*>'
  local template_re='\$\{\{.*\}\}'
  local word_re='(^|[^A-Za-z0-9_])(TODO|FIXME|TBD|REPLACE_ME|CHANGEME|PLACEHOLDER|SHA_HERE)([^A-Za-z0-9_]|$)'
  if [[ "$value" =~ $angle_re ]] ||
     [[ "$value" =~ $template_re ]] ||
     [[ "$value" =~ $word_re ]]; then
    return 0
  fi
  return 1
}

audit_workflow_sha_pins() {
  local failures=0
  local line_no raw_line trimmed spec ref comment

  if [[ -L "$WORKFLOW_DIR" || ! -d "$WORKFLOW_DIR" ]]; then
    echo "Workflow audit failed: directory not found or symlink: $WORKFLOW_DIR" >&2
    return 1
  fi

  shopt -s nullglob
  local workflows=("${WORKFLOW_DIR}"/*.yml "${WORKFLOW_DIR}"/*.yaml)
  shopt -u nullglob

  if (( ${#workflows[@]} == 0 )); then
    echo "Workflow audit failed: no workflow files found in $WORKFLOW_DIR" >&2
    return 1
  fi

  for wf in "${workflows[@]}"; do
    if [[ -L "$wf" ]]; then
      echo "Workflow audit failed: workflow must not be a symlink: $wf" >&2
      failures=$((failures + 1))
      continue
    fi

    line_no=0
    while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
      line_no=$((line_no + 1))
      raw_line="${raw_line%$'\r'}"
      trimmed="${raw_line#"${raw_line%%[![:space:]]*}"}"

      # Fail closed on flow-mapping uses: we cannot parse reliably.
      if [[ "$trimmed" =~ ^-[[:space:]]*\{ ]] && [[ "$trimmed" == *"uses"* ]]; then
        printf 'Audit failure (%s:%d): flow-mapping uses: not auditable: %s\n' \
          "$wf" "$line_no" "$raw_line" >&2
        failures=$((failures + 1))
        continue
      fi

      # Step-level `- uses:`, job-level `uses:`, quoted key, space before colon.
      if [[ "$trimmed" =~ ^(-[[:space:]]+)?[\"\']?uses[\"\']?[[:space:]]*:[[:space:]]*(.+)$ ]]; then
        spec="${BASH_REMATCH[2]}"

        comment=""
        if [[ "$spec" =~ ^([^#]+)#(.*)$ ]]; then
          spec="${BASH_REMATCH[1]}"
          comment="${BASH_REMATCH[2]}"
        fi

        spec="${spec%"${spec##*[![:space:]]}"}"
        spec="${spec#[\"\']}"
        spec="${spec%[\"\']}"
        comment="${comment#"${comment%%[![:space:]]*}"}"
        comment="${comment%"${comment##*[![:space:]]}"}"

        case "$spec" in
          ./*)
            continue
            ;;
          docker://*)
            if ! [[ "$spec" =~ ^docker://[^@[:space:]]+@sha256:[0-9a-f]{64}$ ]]; then
              printf 'Audit failure (%s:%d): docker image not digest-pinned: %s\n' \
                "$wf" "$line_no" "$spec" >&2
              failures=$((failures + 1))
            fi
            continue
            ;;
        esac

        if has_placeholder_token "$spec"; then
          printf 'Audit failure (%s:%d): placeholder token in uses: %s\n' \
            "$wf" "$line_no" "$spec" >&2
          failures=$((failures + 1))
          continue
        fi

        if [[ "$spec" != *@* ]]; then
          printf 'Audit failure (%s:%d): missing @ref in uses: %s\n' \
            "$wf" "$line_no" "$spec" >&2
          failures=$((failures + 1))
          continue
        fi

        ref="${spec##*@}"
        if ! [[ "$ref" =~ ^[0-9a-f]{40}$ ]]; then
          printf 'Audit failure (%s:%d): ref is not a 40-char lowercase SHA: %s\n' \
            "$wf" "$line_no" "$ref" >&2
          failures=$((failures + 1))
          continue
        fi

        if [[ "$comment" =~ ^[0-9]+(\.[0-9]+){0,2}([[:space:]]|\(|$) ]]; then
          printf 'Audit failure (%s:%d): version comment missing leading v for %s (got: "%s")\n' \
            "$wf" "$line_no" "$spec" "$comment" >&2
          failures=$((failures + 1))
          continue
        fi

        if ! [[ "$comment" =~ ^v[0-9]+(\.[0-9]+){0,2}([-.][0-9A-Za-z]+)?([[:space:]]|\(|$) ]]; then
          printf 'Audit failure (%s:%d): missing or malformed version comment for %s (got: "%s")\n' \
            "$wf" "$line_no" "$spec" "$comment" >&2
          failures=$((failures + 1))
          continue
        fi
      fi
    done < "$wf"
  done

  if (( failures > 0 )); then
    echo "Workflow audit failed: ${failures} unpinned or improperly commented uses: entry/entries." >&2
    return 1
  fi

  echo "Workflow audit passed: all external uses: entries are pinned to 40-char SHAs with v-prefixed version comments."
}

audit_workflow_sha_pins
