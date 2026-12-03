# drive-data-analyst

A conversational data analyst agent built with the [Mistral Agents SDK](https://docs.mistral.ai/studio/agents/getting-started/quickstart/).

You give it a link to a CSV file in your Google Drive and ask questions in plain
language. The agent fetches the file through your Google Drive connector
(`google_drive_mcp`, acting as the user who starts the session), then answers
exclusively through four fixed tools. The agent runs with the default `NoSandbox`
(no shell, file, or process tools) and all four data tools use
`model_access="direct"`; the model has no way to execute code against your data
other than calling these tools:

| Tool | What it does |
| --- | --- |
| `data.load_csv` | Parses the downloaded CSV text into the session's dataset |
| `data.describe_columns` | Per-column type, nulls, unique count, numeric stats / top values |
| `data.filter_rows` | Filters rows with a fixed set of operators (ANDed conditions) |
| `data.group_by_aggregate` | Group-by aggregates from a fixed function allowlist (sum, mean, median, min, max, count, nunique, std) |

Sessions are stored by Mistral when deployed, so follow-up questions in the same
conversation remember the file and everything discussed.

Note: the Drive connector's own tools are invoked through the SDK's programmatic
tool-calling builtin (the SDK requires it for connectors); with `NoSandbox` that
builtin can only call tools, never touch the filesystem, network, or the data.

## Run locally

```bash
uv run --env-file .env python -c "import main"   # needs MISTRAL_API_KEY in .env
uv run agents chat                                 # interactive local chat
uv run python test_agent.py                        # offline test with a scripted model
```

## Deploy (Mistral-managed)

```bash
git push          # the deploy builds the pushed commit
mistral agents deploy
```

After deploy, chat with the agent in Vibe Code Web at
`https://chat.mistral.ai/managed-agents/drive-data-analyst`, or from code with
`agents.Agent.load_from(agent_name="drive-data-analyst")`.
