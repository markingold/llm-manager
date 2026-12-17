from typing import Any, Literal

from pydantic import BaseModel, Field


class RouterProviderPreferences(BaseModel):
    strategy: Literal[
        "default",
        "local_first",
        "free_first",
        "paid_first",
        "best_available",
        "strict_provider",
    ] = "default"
    service_tier: Literal["default", "local", "low", "medium", "high"] = "default"
    free_only: bool | None = None
    paid_allowed: bool | None = None
    allow_fallbacks: bool | None = None
    preferred_provider: str | None = None
    preferred_model_tags: list[str] = Field(default_factory=list)


class RouterModelPreferences(BaseModel):
    preferred_model: str | None = None
    preferred_model_tags: list[str] = Field(default_factory=list)


class RouterChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str


class RouterChatRequest(BaseModel):
    model_config = {"protected_namespaces": ()}
    task_type: Literal["chat"] = "chat"
    project_id: str | None = None
    messages: list[RouterChatMessage] = Field(default_factory=list)
    system: str | None = None
    no_thinking: bool = False
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stop: list[str] = Field(default_factory=list)
    json_schema: dict[str, Any] | None = None
    tools: list[dict[str, Any]] = Field(default_factory=list)
    provider_preferences: RouterProviderPreferences = Field(default_factory=RouterProviderPreferences)
    model_preferences: RouterModelPreferences = Field(default_factory=RouterModelPreferences)
    metadata: dict[str, Any] = Field(default_factory=dict)

    def provider_json_schema(self) -> dict[str, Any] | None:
        """Normalize a raw JSON Schema to the OpenAI response-format envelope."""
        if self.json_schema is None:
            return None
        if isinstance(self.json_schema.get("schema"), dict):
            return {
                "name": str(self.json_schema.get("name") or "structured_response"),
                "strict": bool(self.json_schema.get("strict", True)),
                "schema": self.json_schema["schema"],
            }
        return {
            "name": "structured_response",
            "strict": True,
            "schema": self.json_schema,
        }


class RouterChoice(BaseModel):
    index: int = 0
    message: dict[str, Any]
    finish_reason: str = "stop"


class RouterUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class RouterChatResponse(BaseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    provider: str
    strategy: str
    choices: list[RouterChoice]
    usage: RouterUsage
    routing: dict[str, Any]


class RouterWebSearchConfig(BaseModel):
    external_web_access: bool = True
    tool_choice: Literal["auto", "required"] = "required"


class RouterResearchRequest(BaseModel):
    """Hosted OpenAI web research with a strict structured result."""

    model_config = {"protected_namespaces": ()}
    task_type: Literal["research"] = "research"
    project_id: str | None = None
    instructions: str = Field(min_length=1, max_length=30_000)
    input: str | dict[str, Any] | list[Any]
    json_schema: dict[str, Any]
    max_output_tokens: int = Field(default=6000, ge=64, le=100_000)
    web_search: RouterWebSearchConfig = Field(default_factory=RouterWebSearchConfig)
    provider_preferences: RouterProviderPreferences = Field(
        default_factory=lambda: RouterProviderPreferences(
            strategy="strict_provider",
            service_tier="high",
            paid_allowed=True,
            allow_fallbacks=False,
            preferred_provider="openai",
        )
    )
    model_preferences: RouterModelPreferences = Field(default_factory=RouterModelPreferences)
    metadata: dict[str, Any] = Field(default_factory=dict)

    def provider_json_schema(self) -> dict[str, Any]:
        if isinstance(self.json_schema.get("schema"), dict):
            return {
                "name": str(self.json_schema.get("name") or "research_result"),
                "strict": bool(self.json_schema.get("strict", True)),
                "schema": self.json_schema["schema"],
            }
        return {
            "name": "research_result",
            "strict": True,
            "schema": self.json_schema,
        }


class RouterResearchSource(BaseModel):
    url: str
    title: str | None = None
    source_type: str = "web"


class RouterResearchResponse(BaseModel):
    id: str
    object: str = "response.research"
    created: int
    model: str
    provider: Literal["openai"] = "openai"
    output: Any
    sources: list[RouterResearchSource] = Field(default_factory=list)
    usage: RouterUsage
    routing: dict[str, Any]


class RouterCompletionRequest(BaseModel):
    model_config = {"protected_namespaces": ()}
    task_type: Literal["completion"] = "completion"
    project_id: str | None = None
    prompt: str
    system: str | None = None
    no_thinking: bool = False
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stop: list[str] = Field(default_factory=list)
    provider_preferences: RouterProviderPreferences = Field(default_factory=RouterProviderPreferences)
    model_preferences: RouterModelPreferences = Field(default_factory=RouterModelPreferences)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RouterCompletionChoice(BaseModel):
    index: int = 0
    text: str = ""
    finish_reason: str = "stop"


class RouterCompletionResponse(BaseModel):
    id: str
    object: str = "text_completion"
    created: int
    model: str
    provider: str
    strategy: str
    choices: list[RouterCompletionChoice]
    usage: RouterUsage
    routing: dict[str, Any]


class RouterEmbedRequest(BaseModel):
    model_config = {"protected_namespaces": ()}
    task_type: Literal["embed"] = "embed"
    project_id: str | None = None
    input: str | list[str]
    provider_preferences: RouterProviderPreferences = Field(default_factory=RouterProviderPreferences)
    model_preferences: RouterModelPreferences = Field(default_factory=RouterModelPreferences)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RouterEmbedDatum(BaseModel):
    index: int
    embedding: list[float]


class RouterEmbedResponse(BaseModel):
    id: str
    object: str = "list"
    created: int
    model: str
    provider: str
    strategy: str
    data: list[RouterEmbedDatum]
    usage: RouterUsage
    routing: dict[str, Any]
