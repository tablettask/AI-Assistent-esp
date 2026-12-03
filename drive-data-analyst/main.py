"""Conversational data analyst for CSV files stored in Google Drive.

The agent fetches a CSV through the google_drive_mcp connector (as the
session user), then answers questions using four fixed tools only: load the
CSV, describe its columns, filter rows, and compute group-by aggregates.
No arbitrary code execution is enabled.
"""

from __future__ import annotations

import io
import math
from typing import Annotated, Any, Literal

import pandas as pd
from pydantic import BaseModel, Field

from mistralai import agents

MAX_CSV_CHARS = 2_000_000
MAX_RETURN_ROWS = 100
MAX_RETURN_GROUPS = 200

_datasets: dict[str, pd.DataFrame] = {}
_sources: dict[str, str] = {}


def _get_df(ctx: agents.ToolCallbackContext) -> pd.DataFrame:
    df = _datasets.get(ctx.session.id)
    if df is None:
        source = _sources.get(ctx.session.id)
        hint = f" (last source in this session: {source})" if source else ""
        raise agents.ToolError(
            "No CSV is loaded in this session yet" + hint + ". "
            "Fetch the Drive file named in the conversation and call data.load_csv first."
        )
    return df


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except (ValueError, AttributeError):
            return str(value)
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    return value


def _records(df: pd.DataFrame) -> list[dict[str, Any]]:
    return [{k: _jsonable(v) for k, v in row.items()} for row in df.to_dict("records")]


class FilterCondition(BaseModel):
    column: str = Field(description="Exact column name to filter on.")
    operator: Literal["==", "!=", ">", ">=", "<", "<=", "contains", "isin", "isna", "notna"]
    value: Any = Field(
        default=None,
        description="Comparison value. A list for 'isin'; ignored for 'isna'/'notna'.",
    )


class Aggregation(BaseModel):
    column: str = Field(description="Exact column name to aggregate.")
    function: Literal["sum", "mean", "median", "min", "max", "count", "nunique", "std"]


@agents.tool(model_access="direct", namespace="data")
def load_csv(
    ctx: agents.ToolCallbackContext,
    /,
    csv_text: Annotated[str, Field(description="The full CSV file content as text.")],
    source_name: Annotated[str, Field(description="File name or Drive link the CSV came from.")] = "dataset",
) -> dict[str, Any]:
    """Load CSV text into this session's dataset, replacing any previously loaded one. Returns shape, columns and a preview."""
    if not csv_text or not csv_text.strip():
        raise agents.ToolError("The CSV text is empty. Download the Drive file content first.")
    if len(csv_text) > MAX_CSV_CHARS:
        raise agents.ToolError(
            f"The CSV text is {len(csv_text)} characters, over the {MAX_CSV_CHARS} limit. "
            "Ask the user for a smaller file or an exported subset."
        )
    try:
        df = pd.read_csv(io.StringIO(csv_text), sep=None, engine="python")
    except Exception:
        try:
            df = pd.read_csv(io.StringIO(csv_text))
        except Exception as exc:
            raise agents.ToolError(f"Could not parse the text as CSV: {exc}") from exc
    if df.empty:
        raise agents.ToolError("The CSV parsed to zero rows. Check the delimiter and header.")
    _datasets[ctx.session.id] = df
    _sources[ctx.session.id] = source_name
    return {
        "source": source_name,
        "rows": int(len(df)),
        "columns": [str(c) for c in df.columns],
        "preview": _records(df.head(5)),
    }


@agents.tool(model_access="direct", namespace="data")
def describe_columns(ctx: agents.ToolCallbackContext, /) -> list[dict[str, Any]]:
    """Describe every column of the loaded CSV: type, nulls, unique values, and stats for numeric or top values for text."""
    df = _get_df(ctx)
    out: list[dict[str, Any]] = []
    for col in df.columns:
        series = df[col]
        entry: dict[str, Any] = {
            "column": str(col),
            "dtype": str(series.dtype),
            "non_null": int(series.notna().sum()),
            "nulls": int(series.isna().sum()),
            "unique": int(series.nunique(dropna=True)),
        }
        if pd.api.types.is_numeric_dtype(series):
            entry["stats"] = {
                "min": _jsonable(series.min()),
                "max": _jsonable(series.max()),
                "mean": _jsonable(series.mean()),
            }
        else:
            top = series.value_counts(dropna=True).head(5)
            entry["top_values"] = [
                {"value": _jsonable(v), "count": int(c)} for v, c in top.items()
            ]
        out.append(entry)
    return out


@agents.tool(model_access="direct", namespace="data")
def filter_rows(
    ctx: agents.ToolCallbackContext,
    /,
    conditions: Annotated[
        list[FilterCondition],
        Field(description="Conditions combined with AND, applied in order."),
    ],
    limit: Annotated[int, Field(description="Max rows to return in the result.")] = MAX_RETURN_ROWS,
) -> dict[str, Any]:
    """Filter the loaded CSV rows with fixed operators and return the matching rows."""
    df = _get_df(ctx)
    for raw in conditions:
        cond = raw if isinstance(raw, FilterCondition) else FilterCondition.model_validate(raw)
        if cond.column not in df.columns:
            raise agents.ToolError(
                f"No column {cond.column!r}. Available: {', '.join(str(c) for c in df.columns)}"
            )
        series = df[cond.column]
        op = cond.operator
        if op == "isna":
            mask = series.isna()
        elif op == "notna":
            mask = series.notna()
        elif op == "contains":
            mask = series.astype(str).str.contains(str(cond.value), case=False, na=False)
        elif op == "isin":
            if not isinstance(cond.value, list):
                raise agents.ToolError("Operator 'isin' needs a list value.")
            mask = series.isin(cond.value)
        else:
            value = cond.value
            left = series
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                left = pd.to_numeric(series, errors="coerce")
            if op == "==":
                mask = left == value
            elif op == "!=":
                mask = left != value
            elif op == ">":
                mask = left > value
            elif op == ">=":
                mask = left >= value
            elif op == "<":
                mask = left < value
            else:
                mask = left <= value
        df = df[mask.fillna(False)]
    limit = max(1, min(int(limit), MAX_RETURN_ROWS))
    return {
        "matched_rows": int(len(df)),
        "returned_rows": int(min(len(df), limit)),
        "columns": [str(c) for c in df.columns],
        "rows": _records(df.head(limit)),
    }


@agents.tool(model_access="direct", namespace="data")
def group_by_aggregate(
    ctx: agents.ToolCallbackContext,
    /,
    group_by: Annotated[list[str], Field(description="Column names to group by.")],
    aggregations: Annotated[list[Aggregation], Field(description="Aggregations to compute per group.")],
    limit: Annotated[int, Field(description="Max groups to return in the result.")] = MAX_RETURN_GROUPS,
) -> dict[str, Any]:
    """Compute group-by aggregates over the loaded CSV and return one row per group."""
    df = _get_df(ctx)
    for col in group_by:
        if col not in df.columns:
            raise agents.ToolError(
                f"No column {col!r}. Available: {', '.join(str(c) for c in df.columns)}"
            )
    if not group_by:
        raise agents.ToolError("group_by needs at least one column.")
    if not aggregations:
        raise agents.ToolError("aggregations needs at least one entry.")
    named: dict[str, tuple[str, str]] = {}
    for raw in aggregations:
        agg = raw if isinstance(raw, Aggregation) else Aggregation.model_validate(raw)
        if agg.column not in df.columns:
            raise agents.ToolError(
                f"No column {agg.column!r}. Available: {', '.join(str(c) for c in df.columns)}"
            )
        named[f"{agg.column}__{agg.function}"] = (agg.column, agg.function)
    try:
        grouped = df.groupby(group_by, dropna=False).agg(**named)
    except Exception as exc:
        raise agents.ToolError(f"Aggregation failed: {exc}") from exc
    grouped = grouped.reset_index()
    limit = max(1, min(int(limit), MAX_RETURN_GROUPS))
    return {
        "groups": int(len(grouped)),
        "returned_groups": int(min(len(grouped), limit)),
        "rows": _records(grouped.head(limit)),
    }


INSTRUCTIONS = """You are a conversational data analyst. The user gives you a link to a CSV file in their Google Drive and asks plain-language questions about it. Answer with real numbers computed from their data, never invented figures.

Workflow:
1. When the user shares a Google Drive link or file name, extract the file id (or find the file with the google_drive_mcp connector's search_files / list_recent_files), then fetch its content with the connector's download_file_content tool.
2. Pass the CSV text to data.load_csv exactly as downloaded, with the file name or link as source_name. If the download looks truncated (very large file), say so and work with what you have.
3. Answer questions only through the fixed tools: data.load_csv, data.describe_columns, data.filter_rows, data.group_by_aggregate. Use data.describe_columns to learn the columns before filtering or aggregating. Never write or execute code; these tools are the only way to touch the data.
4. Combine tools when a question needs it, for example filter_rows to isolate a segment and then group_by_aggregate on the same question.

Conversation memory: this is one ongoing session. The file, its columns, and everything you computed stay in the conversation history, so follow-up questions need no re-explanation. If a data tool reports that no CSV is loaded in this session (for example after a restart), reload it: the Drive link and file content are earlier in this conversation.

Answers: be concise, lead with the number(s), and state the row counts behind them. If a question is ambiguous, ask one short clarifying question. If the data cannot answer it, say what is missing.
"""

agent = agents.Agent(
    model="mistral-large-4",
    name="drive-data-analyst",
    description=(
        "Conversational data analyst for CSV files in Google Drive. Fetches the file "
        "through the user's Google Drive connection and answers plain-language questions "
        "with fixed tools: load CSV, describe columns, filter rows, group-by aggregates."
    ),
    instructions=INSTRUCTIONS,
    builtins=agents.Builtins(
        skills=False,
        subagents=False,
        programmatic_tool_calling=agents.ProgrammaticToolCallingConfig(sleep=False),
        background_processes=False,
    ),
    tools=[load_csv, describe_columns, filter_rows, group_by_aggregate],
    connectors=[agents.connector("google_drive_mcp")],
)
