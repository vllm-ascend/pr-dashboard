"""The GraphQL documents the collector sends.

Every document is assembled by :func:`document`, which refuses an unbalanced
brace count: a hand-joined query with one bracket too many otherwise fails
only against the live API.
"""
from __future__ import annotations

RATE_LIMIT = "rateLimit { limit cost remaining resetAt }"

# Field sets shared by the first page and the follow-up pages of a connection,
# so a later page cannot silently return less than the first one.
REVIEW_FIELDS = "databaseId state submittedAt body author { login __typename } comments { totalCount }"
CONTEXT_FIELDS = "__typename ... on CheckRun { databaseId name status conclusion startedAt } ... on StatusContext { context state createdAt }"

REVIEW_FRAGMENT = f"fragment reviewNode on PullRequestReview {{ {REVIEW_FIELDS} }}"
# The check contexts are spread inline in every document: their union type
# has been renamed between API versions (CheckRunOrStatusContext is gone),
# and naming a type the schema does not know fails the whole query.

DETAIL_FRAGMENT = f"""
fragment pr on PullRequest {{
  number title createdAt updatedAt isDraft mergeable mergeStateStatus
  author {{ login __typename }}
  authorAssociation additions deletions changedFiles
  labels(first: 30) {{ nodes {{ name }} }}
  reviewRequests(first: 50) {{ nodes {{ requestedReviewer {{ __typename ... on User {{ login }} ... on Team {{ name }} }} }} }}
  headRefOid
  commits(last: 5) {{ nodes {{ commit {{ committedDate pushedDate }} }} }}
  statusCheckRollup {{
    contexts(first: 100) {{ totalCount pageInfo {{ hasNextPage endCursor }} nodes {{ {CONTEXT_FIELDS} }} }}
  }}
  reviews(last: 100) {{ totalCount pageInfo {{ hasPreviousPage startCursor }} nodes {{ {REVIEW_FIELDS} }} }}
  reviewThreads(first: 100) {{ nodes {{ isResolved }} }}
  reviewDecision
  files(first: 100) {{ totalCount pageInfo {{ hasNextPage endCursor }} nodes {{ path }} }}
}}
"""

OPEN_PAGE = """
query($owner: String!, $repo: String!, $after: String) {
  rateLimit { limit cost remaining resetAt }
  repository(owner: $owner, name: $repo) {
    pullRequests(states: [OPEN], first: 100, after: $after, orderBy: {field: CREATED_AT, direction: DESC}) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes { number createdAt updatedAt isDraft mergeable author { login } labels(first: 30) { nodes { name } } }
    }
  }
}
"""

# Only what the review history needs; a page of 100 closed PRs is heavy
# enough without labels and sizes, and the page size can be stepped down
# when GitHub times out on one.
CLOSED_PAGE = (
    """
query($owner: String!, $repo: String!, $after: String, $first: Int!) {
  rateLimit { limit cost remaining resetAt }
  repository(owner: $owner, name: $repo) {
    pullRequests(states: [MERGED, CLOSED], first: $first, after: $after, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number createdAt updatedAt closedAt mergedAt mergedBy { login }
        author { login __typename }
        reviews(last: 100) { pageInfo { hasPreviousPage startCursor } nodes { ...reviewNode } }
      }
    }
  }
}
"""
    + REVIEW_FRAGMENT
)

# A PR with more than 100 of one connection needs the rest: earlier reviews,
# later files, later check contexts. One document per connection, so asking
# for the second page of files does not also drag along a page of reviews.
OVERFLOW_HEAD = """
query($owner: String!, $repo: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
"""
OVERFLOW_TAIL = """
    }
  }
}
"""
REVIEWS_BEFORE = OVERFLOW_HEAD + "reviews(last: 100, before: $cursor) { pageInfo { hasPreviousPage startCursor } nodes { ...reviewNode } }" + OVERFLOW_TAIL + REVIEW_FRAGMENT
FILES_AFTER = OVERFLOW_HEAD + "files(first: 100, after: $cursor) { totalCount pageInfo { hasNextPage endCursor } nodes { path } }" + OVERFLOW_TAIL
CONTEXTS_AFTER = (
    OVERFLOW_HEAD
    + "statusCheckRollup { contexts(first: 100, after: $cursor) { pageInfo { hasNextPage endCursor } nodes { "
    + CONTEXT_FIELDS
    + " } } }"
    + OVERFLOW_TAIL
)


# Issues updated since a moment, open and closed, with the comments that
# tell who has answered. The first page of comments feeds the reply counts;
# the last few say who spoke most recently.
ISSUE_FIELDS = "number title createdAt updatedAt closedAt state author { login __typename } authorAssociation labels(first: 30) { nodes { name } }"
COMMENT_FIELDS = "author { login __typename } authorAssociation createdAt"
ISSUE_FRAGMENT = f"fragment issueNode on Issue {{ {ISSUE_FIELDS} comments(first: 20) {{ totalCount nodes {{ {COMMENT_FIELDS} }} }} tail: comments(last: 5) {{ nodes {{ {COMMENT_FIELDS} }} }} }}"

def document(*parts: str) -> str:
    """Join query fragments and check that every brace is closed where it opens."""
    text = "\n".join(part.strip("\n") for part in parts)
    depth = 0
    for char in text:
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        if depth < 0:
            raise ValueError(f"unbalanced GraphQL document: {text[:80]!r}")
    if depth != 0:
        raise ValueError(f"unbalanced GraphQL document ({depth} unclosed): {text[:80]!r}")
    return text


def detail_query(numbers: list[int]) -> str:
    """One query carrying the full record of several PRs, addressed as ``p0..pN``."""
    aliases = " ".join(f"p{i}: pullRequest(number: {number}) {{ ...pr }}" for i, number in enumerate(numbers))
    return document(
        "query($owner: String!, $repo: String!) {",
        RATE_LIMIT,
        "repository(owner: $owner, name: $repo) {",
        aliases,
        "}",
        "}",
        DETAIL_FRAGMENT,
    )


def mergeable_query(numbers: list[int]) -> str:
    aliases = " ".join(f"p{i}: pullRequest(number: {number}) {{ number mergeable }}" for i, number in enumerate(numbers))
    return document(
        "query($owner: String!, $repo: String!) {",
        "repository(owner: $owner, name: $repo) {",
        aliases,
        "}",
        "}",
    )


OPEN_PAGE = document(OPEN_PAGE)
CLOSED_PAGE = document(CLOSED_PAGE)
REVIEWS_BEFORE = document(REVIEWS_BEFORE)
FILES_AFTER = document(FILES_AFTER)
CONTEXTS_AFTER = document(CONTEXTS_AFTER)
ISSUES_PAGE = document(
    """
query($owner: String!, $repo: String!, $states: [IssueState!], $since: DateTime, $after: String, $first: Int!) {
  rateLimit { limit cost remaining resetAt }
  repository(owner: $owner, name: $repo) {
    issues(first: $first, after: $after, states: $states, filterBy: {since: $since}, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes { ...issueNode }
    }
  }
}
""",
    ISSUE_FRAGMENT,
)


