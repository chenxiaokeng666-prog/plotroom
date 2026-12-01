#!/bin/bash
# Updates the branch of each open pull request that has auto-merge on and is behind main (GitHub
# merges main into it; never a force-push). Run by .github/workflows/update-behind.yml with
# GH_TOKEN set to the secret UPDATE_BEHIND_TOKEN: a push made with GITHUB_TOKEN would not start the
# pull request's CI. A pull request whose update fails (a conflict, say) is named in a warning and
# the rest go on. Exit 1 only when the list cannot be read.
# While the secret is missing it updates nothing and passes with a warning that names it, so a
# repository without it does not get a red run on every push to main.
set -uo pipefail
repo=${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is the repository, owner/name}
if [ -z "${GH_TOKEN:-}" ]; then
    echo "::warning title=update-behind::the repository secret UPDATE_BEHIND_TOKEN is not set. Create a fine-grained personal access token for ${repo} (Contents and Pull requests: read and write) and store it under that name (Settings, Secrets and variables, Actions); until then no pull request is updated."
    exit 0
fi
prs=$(gh pr list --repo "$repo" --state open --limit 1000 --json number,headRefOid,autoMergeRequest --jq '.[]|select(.autoMergeRequest!=null)|"\(.number) \(.headRefOid)"') || {
    echo "::error title=update-behind::could not list the open pull requests"
    exit 1
}
while read -r n sha; do
    [ -n "${n:-}" ] || continue
    behind=$(gh api "repos/${repo}/compare/main...${sha}" --jq .behind_by 2>/dev/null) || behind=""
    case "$behind" in ''|*[!0-9]*) echo "::warning::#$n: could not compare with main"; continue;; esac
    if [ "$behind" = 0 ]; then echo "#$n: up to date"; continue; fi
    if gh api -X PUT "repos/${repo}/pulls/${n}/update-branch" -f expected_head_sha="$sha" > /dev/null 2>&1; then
        echo "#$n: $behind commits behind; branch updated"
    else
        echo "::warning::#$n: $behind commits behind, and the branch update failed (a conflict, or the head moved)"
    fi
done <<< "$prs"
