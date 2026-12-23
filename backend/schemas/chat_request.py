from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ChatMessage(BaseModel):
    """
        One turn of the conversation, as plain text
    """
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=20_000)


class ChatRequestModel(BaseModel):
    """
        Pydantic model for validating chat request payloads
    """
    provider: Literal["gemini", "claude", "bedrock"] | None = Field(None, description="Which AI answers. Omit for the default.")
    messages: list[ChatMessage] = Field(..., min_length=1, max_length=50, description="The conversation so far, oldest first. The last message is the new question.")

    @field_validator("messages")
    @classmethod
    def starts_and_ends_with_user(cls, messages: list[ChatMessage]) -> list[ChatMessage]:
        if messages[0].role != "user" or messages[-1].role != "user":
            raise ValueError("The first and last messages must be from the user.")
        return messages
