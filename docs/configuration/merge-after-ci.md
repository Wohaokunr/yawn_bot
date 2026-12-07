# Merge eligible PRs after CI

The default-branch **Merge eligible PR after CI** workflow reacts to successful
GitHub Actions PR completions. It does not poll, enable native auto-merge, or
edit branch or repository settings. To enable it, a maintainer must review and
merge the workflow's own PR normally. Completion events from before it is
installed are not replayed.

The CI workflow tests `dot/**` branches on pull requests, not on branch pushes.
This avoids a duplicate push run keeping a green PR temporarily unmergeable
when its completion is processed. Open a pull request to start CI for a new Dot
branch. Main and other branches retain push CI; all PR CI jobs stay unchanged.

The worker reads the single linked PR and verifies its exact head SHA and
available base snapshots for each workflow. It reads the main branch reference
both during eligibility checks and just before the merge API request. If the
cached PR base differs or main moves during the checks, it leaves the PR open.
It accepts only open, non-draft, same-repository PRs targeting `main`, created
after 2026-12-04 08:21:07 UTC by the owner account
used by the Dot's GitHub connection. It checks the latest PR CI run and each
job, allows the existing path-conditional suites to skip only when not needed,
and also checks License compliance when its paths match or it ran for the PR.
The head's combined commit status, blocking reviews, and GitHub mergeability
must also permit the merge. A missing or ambiguous GitHub association, stale
base, new run, or large/incomplete metadata list leaves the PR for normal
review. An already-green PR whose other blockers clear later needs a new
qualifying completion or a normal manual merge.

Changes to workflow/CI, deployment, dependencies and their license payloads,
database migrations, sandbox, and known production authorization paths stay
manual. This includes the Telegram adapter and private-pilot authorization
composition. This first path-based policy is not a substitute for human review
of sensitive behavior elsewhere. No PR source, artifact, or PR text is executed
in the privileged job. The worker uses only its job's GitHub token and calls the
ordinary GitHub merge API with an expected head SHA. It never uses an admin
bypass, submits a review, or retries a merge through another method.

[GitHub's token recursion rules](https://docs.github.com/en/actions/concepts/security/github_token#when-github_token-triggers-workflow-runs)
mean a merge by the job's token does not start the usual post-merge `push` or
`pull_request: closed` **Actions workflows**. This workflow deliberately does
not add a dispatch, deployment, or extra credential to work around that.
