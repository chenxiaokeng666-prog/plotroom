#!/bin/bash
# Updates the branch of each open pull request that has auto-merge on and is behind main (GitHub
# merges main into it; never a force-push). Run by .github/workflows/update-behind.yml with
# GH_TOKEN set to the secret UPDATE_BEHIND_TOKEN: a push made with GITHUB_TOKEN would not start the
# pull request's CI. A pull request whose update fails (a conflict, say) is named in a warning and
# the rest go on. Exit 1 only when the list cannot be read.
# A pull request authored by the Dependabot app is not updated this way: the merge commit would not
# be Dependabot's, and the merge gate (rule 4 in docs/auto-merge.md) passes a Dependabot pull request
# only while every commit on it is Dependabot's own. The script comments `@dependabot rebase`
# instead, so Dependabot makes the new commit itself, and it never pushes to the pull request. The
# app is matched by identity (`is_bot` with the login `dependabot`, `app/dependabot` or
# `dependabot[bot]`), never by a `dependabot/` branch name. A `@dependabot rebase` comment from an
# owner, member or collaborator that is newer than the head commit is a pending request: nothing
# more is posted and the log says a rebase is already requested.
# The comment is an issue comment, which a fine-grained token may post with Pull requests: write
# (Issues: write would do as well), so the token needs nothing beyond the two permissions above.
# While the secret is missing it updates nothing and passes with a warning that names it, so a
# repository without it does not get a red run on every push to main.
set -uo pipefail
repo=${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is the repository, owner/name}
if [ -z "${GH_TOKEN:-}" ]; then
    echo "::warning title=update-behind::the repository secret UPDATE_BEHIND_TOKEN is not set. Create a fine-grained personal access token for ${repo} (Contents and Pull requests: read and write) and store it under that name (Settings, Secrets and variables, Actions); until then no pull request is updated."
    exit 0
fi
prs=$(gh pr list --repo "$repo" --state open --limit 1000 --json number,headRefOid,autoMergeRequest,author --jq '.[]|select(.autoMergeRequest!=null)|"\(.number) \(.headRefOid) \(.author.is_bot==true and (.author.login|IN("dependabot","app/dependabot","dependabot[bot]")))"') || {
    echo "::error title=update-behind::could not list the open pull requests"
    exit 1
}
# Asks Dependabot to rebase pull request $1 (head $2, $3 commits behind) unless a request is pending.
request_rebase() {
    local n=$1 sha=$2 behind=$3 head_date asked stamp LC_COLLATE=C
    # Only a request from someone with write-level standing counts as pending: Dependabot ignores
    # the rest, and anyone may comment on a public repository. A head date that is not a UTC
    # timestamp (gh prints `null` for a missing field) is as good as unreadable.
    if ! head_date=$(gh api "repos/${repo}/commits/${sha}" --jq .commit.committer.date 2>/dev/null) ||
        [[ ! "$head_date" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] ||
        ! asked=$(gh api --paginate "repos/${repo}/issues/${n}/comments" --jq '.[]|select((.author_association|IN("OWNER","MEMBER","COLLABORATOR")) and (.body|test("^\\s*@dependabot rebase(\\s|$)")))|.created_at' 2>/dev/null); then
        echo "::warning::#$n: $behind commits behind, and the Dependabot rebase request was not made (could not read the head commit or the comments)"
        return
    fi
    # ISO 8601 UTC stamps compare as strings; a comment from the same second as the head is not newer.
    while read -r stamp; do
        if [[ -n "$stamp" && "$stamp" > "$head_date" ]]; then
            echo "#$n: $behind commits behind; a Dependabot rebase is already requested"
            return
        fi
    done <<< "$asked"
    if gh api -X POST "repos/${repo}/issues/${n}/comments" -f body="@dependabot rebase" > /dev/null 2>&1; then
        echo "#$n: $behind commits behind; asked Dependabot to rebase"
    else
        echo "::warning::#$n: $behind commits behind, and the comment asking Dependabot to rebase failed"
    fi
}
while read -r n sha dependabot; do
    [ -n "${n:-}" ] || continue
    behind=$(gh api "repos/${repo}/compare/main...${sha}" --jq .behind_by 2>/dev/null) || behind=""
    case "$behind" in ''|*[!0-9]*) echo "::warning::#$n: could not compare with main"; continue;; esac
    if [ "$behind" = 0 ]; then echo "#$n: up to date"; continue; fi
    if [ "$dependabot" = true ]; then
        request_rebase "$n" "$sha" "$behind"
        continue
    fi
    if gh api -X PUT "repos/${repo}/pulls/${n}/update-branch" -f expected_head_sha="$sha" > /dev/null 2>&1; then
        echo "#$n: $behind commits behind; branch updated"
    else
        echo "::warning::#$n: $behind commits behind, and the branch update failed (a conflict, or the head moved)"
    fi
done <<< "$prs"
