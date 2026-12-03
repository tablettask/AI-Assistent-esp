"""Offline test: exercises the tools directly and the agent loop with a scripted model."""

import asyncio

from mistralai import agents

from main import (
    INSTRUCTIONS,
    describe_columns,
    filter_rows,
    group_by_aggregate,
    load_csv,
)

CSV = """region,channel,sales,units
North,online,120,4
North,retail,80,2
South,online,200,7
South,retail,60,1
West,online,150,5
West,retail,90,3
"""


def test_tools_directly() -> None:
    loaded = load_csv(csv_text=CSV, source_name="test.csv")
    assert loaded["rows"] == 6 and loaded["columns"] == ["region", "channel", "sales", "units"], loaded
    cols = describe_columns()
    assert {c["column"] for c in cols} == {"region", "channel", "sales", "units"}
    sales = next(c for c in cols if c["column"] == "sales")
    assert sales["stats"]["min"] == 60 and sales["stats"]["max"] == 200, sales
    filtered = filter_rows(
        conditions=[{"column": "region", "operator": "!=", "value": "South"},
                    {"column": "sales", "operator": ">=", "value": 90}]
    )
    assert filtered["matched_rows"] == 3, filtered
    grouped = group_by_aggregate(
        group_by=["region"],
        aggregations=[{"column": "sales", "function": "sum"}, {"column": "units", "function": "mean"}],
    )
    assert grouped["groups"] == 3, grouped
    north = next(r for r in grouped["rows"] if r["region"] == "North")
    assert north["sales__sum"] == 200 and north["units__mean"] == 3.0, north
    try:
        filter_rows(conditions=[{"column": "nope", "operator": "==", "value": 1}])
        raise AssertionError("expected ToolError")
    except agents.ToolError:
        pass
    print("direct tool tests passed")


async def test_agent_loop() -> None:
    scripted = agents.testing.ScriptedModel(
        [
            agents.testing.call("load_csv", csv_text=CSV, source_name="test.csv"),
            agents.testing.call(
                "group_by_aggregate",
                group_by=["region"],
                aggregations=[{"column": "sales", "function": "sum"}],
            ),
            agents.testing.reply("North sold 200 in total."),
        ]
    )
    scripted_agent = agents.Agent(
        model="mistral-large-4",
        name="drive-data-analyst-test",
        instructions=INSTRUCTIONS,
        builtins=agents.Builtins(
            skills=False,
            subagents=False,
            programmatic_tool_calling=agents.ProgrammaticToolCallingConfig(sleep=False),
            background_processes=False,
        ),
        tools=[load_csv, describe_columns, filter_rows, group_by_aggregate],
    ).override(model=scripted)
    async with agents.local_runtime():
        session = await scripted_agent.start_session()
        state = await session.run("Load the CSV and total sales per region.")
        assert isinstance(state, agents.Completed), state
        assert "200" in state.text, state.text
        calls = [c.name for c in state.tool_calls]
        assert any("load_csv" in c for c in calls) and any("group_by_aggregate" in c for c in calls), calls
        await session.cancel()
    print("scripted agent loop passed")


if __name__ == "__main__":
    test_tools_directly()
    asyncio.run(test_agent_loop())
