"""The assistant: LLM endpoint, limits and subagent models."""

from pydantic import BaseModel, ConfigDict, Field

from contextgraph import Tier


class AgentSettings(BaseModel):
    """The assistant: LLM endpoint, limits and subagent models."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    llm_api_key: str | None = Field(
        default=None,
        description="API key for the LLM provider. Optional for local endpoints.",
        json_schema_extra={
            "secret": True,
            "scope": "both",
            "editable": "live",
            "category": "Agent",
        },
    )

    llm_base_url: str = Field(
        default="https://openrouter.ai/api/v1",
        description=(
            "OpenAI-compatible API base URL. OpenRouter by default, which "
            "reaches every provider through one key. "
            "OpenAI: https://api.openai.com/v1/. Ollama: http://localhost:11434/v1."
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )

    turn_timeout: int = Field(
        default=600,
        ge=1,
        description="Wall clock limit in seconds for one agent turn.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )

    exec_timeout: int = Field(
        default=120,
        ge=1,
        description="Wall clock limit in seconds for one execution tool call.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )

    exec_output_cap: int = Field(
        default=32768,
        ge=1,
        description="Max bytes of combined stdout/stderr kept per execution call.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )

    exec_python: str = Field(
        default="python3",
        description="Interpreter used for the run_python tool.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )

    dryrun_timeout: int = Field(
        default=300,
        ge=1,
        description="Wall clock limit in seconds for one snakemake dry-run call.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )

    tool_call_budget: int = Field(
        default=25,
        ge=1,
        description="Max tool calls in one agent turn.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )

    subagent_models: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Model id per subagent name, as JSON. A named subagent runs on that "
            "model instead of the turn's; each id must be in the model catalogue. "
            "Checked at boot."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Agent"},
    )

    model_tiers: dict[Tier, str] = Field(
        default_factory=dict,
        description=(
            "Model id per tier (fast, standard, frontier), as JSON. Each node "
            "runs on the model its tier maps to; an unmapped tier uses the first "
            "model in the catalogue. Each id must be in the model catalogue, "
            "checked at boot."
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )
