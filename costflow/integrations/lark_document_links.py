"""Bounded interpretation of approved Wiki nodes and project Budget Link values.

No requests are made here. An authorized connector supplies API node data.
Optional missing links remain explicit observations; unreadable links are anomalies.
Neither observation authorizes business deletion or overwriting a manual budget.
"""

from dataclasses import dataclass, replace
from urllib.parse import parse_qs, urlsplit

from costflow.integrations.lark_api_registry import (
    SourceRegistration,
    _identifier,
    registered_sources,
)
from costflow.integrations.lark_business_mapping import FieldBinding, bind_fields


def directory_project_name(value) -> str:
    """Use the displayed directory name, including a verified rich-text URL label.

    The link target is never followed or used as project identity. Other rich
    text objects still fail closed instead of being stringified.
    """
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        raise ValueError("budget_directory_project_name_unreadable")
    parts = []
    for part in value:
        if not isinstance(part, dict) or not isinstance(part.get("text"), str):
            raise ValueError("budget_directory_project_name_unreadable")
        if part.get("type") == "text" and set(part) == {"type", "text"}:
            parts.append(part["text"])
        elif (part.get("type") == "url" and set(part) == {"type", "text", "link"}
              and isinstance(part["link"], str) and len(part["link"]) <= 4096):
            parts.append(part["text"])
        else:
            raise ValueError("budget_directory_project_name_unreadable")
    return "".join(parts)


def budget_directory_fields(schema: list[dict], *, directory: SourceRegistration) -> dict[str, str]:
    """Pin the actually verified directory fields; never fuzzy-match its two Type columns."""
    approved = next(
        source for source in registered_sources() if source.source_id == "budget_directory"
    )
    if directory != approved:
        raise ValueError("budget_directory_not_approved")
    return bind_fields(
        schema,
        (
            FieldBinding("project_name", "fldndr0TSv", 1),
            FieldBinding("project_type", "fldFYneCH2", 3),
            FieldBinding("budget_link", "fld4mCMecK", 15),
        ),
    )


def resolve_wiki(source: SourceRegistration, node: dict) -> SourceRegistration:
    if source.document_kind != "wiki":
        raise ValueError("wiki_source_required")
    expected = "bitable" if source.table_id else "sheet"
    if node.get("node_token") != source.document_token or node.get("obj_type") != expected:
        raise ValueError("wiki_node_identity_or_type_changed")
    return replace(
        source,
        document_kind="base" if expected == "bitable" else "sheets",
        document_token=_identifier(node.get("obj_token")),
    )


@dataclass(frozen=True)
class BudgetLink:
    project_identity: str
    kind: str
    token: str
    sheet_id: str


@dataclass(frozen=True)
class BudgetLinkObservation:
    project_identity: str
    state: str
    link: BudgetLink | None
    issue_code: str | None = None
    project_name: str = ""


def observe_budget_link(
    project_identity: str, value: str | None, *, directory: SourceRegistration
) -> BudgetLinkObservation:
    """Observe one project without turning an absent budget source into a deletion.

    Consumers must retain the project and its accepted/manual budget for either
    unavailable state; this observation alone authorizes no financial write.
    An empty Budget Link says only that no API budget source was supplied; it
    does not prove that the business has no budget. Configuration/identity
    errors still raise instead of becoming harmless-looking source absence.
    """
    try:
        links = budget_links([(project_identity, value)], directory=directory)
    except ValueError as error:
        code = str(error)
        if code in {"budget_directory_not_approved", "budget_project_identity_required"}:
            raise
        if value is None or isinstance(value, str) and not value.strip():
            return BudgetLinkObservation(project_identity, "no_budget_source", None)
        if not isinstance(value, str):
            code = "budget_link_value_unreadable"
        return BudgetLinkObservation(project_identity, "anomalous_budget_link", None, code)
    return BudgetLinkObservation(project_identity, "ready", links[0])


def budget_links(
    values: list[tuple[str, str | None]], *, directory: SourceRegistration
) -> tuple[BudgetLink, ...]:
    """Accept only Budget Link values from the registered budget directory.

    Projects may share a document; retain each project edge but deduplicate exact
    edges. The connector must deduplicate document reads. A removed edge remains
    a reconciliation issue, not deletion authority. No redirects or other hosts
    are followed by this parser.
    """
    approved = next(
        source for source in registered_sources() if source.source_id == "budget_directory"
    )
    if directory != approved:
        raise ValueError("budget_directory_not_approved")
    if len(values) > 10_000:
        raise ValueError("budget_link_limit")
    allowed_hosts = {f"{directory.tenant}.sg.larksuite.com", f"{directory.tenant}.larksuite.com"}
    result = set()
    for project, value in values:
        if not isinstance(project, str) or not project.strip():
            raise ValueError("budget_project_identity_required")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("budget_link_missing")
        if len(value) > 4096:
            raise ValueError("budget_link_too_long")
        try:
            url = urlsplit(value)
            port = url.port
        except ValueError:
            raise ValueError("budget_link_invalid_url") from None
        if (
            url.scheme != "https"
            or url.hostname not in allowed_hosts
            or url.username is not None
            or url.password is not None
            or port not in {None, 443}
        ):
            raise ValueError("budget_link_origin_unapproved")
        parts = url.path.strip("/").split("/")
        if len(parts) != 2 or parts[0] not in {"wiki", "sheets"}:
            raise ValueError("budget_link_document_type_unapproved")
        token = _identifier(parts[1])
        if parts[0] == "wiki" and token == directory.document_token:
            raise ValueError("budget_link_cycle")
        query = parse_qs(url.query, keep_blank_values=True)
        rename_flag = query.pop("renamingWikiNode", None)
        if (rename_flag is not None and rename_flag not in (["false"], ["true"])) or (
            any(key not in {"sheet"} for key in query) or len(query.get("sheet", [])) > 1
        ):
            raise ValueError("budget_link_query_unreviewed")
        sheet = _identifier(query["sheet"][0]) if "sheet" in query else ""
        result.add(BudgetLink(project, parts[0], token, sheet))
    return tuple(
        sorted(
            result, key=lambda item: (item.project_identity, item.kind, item.token, item.sheet_id)
        )
    )
