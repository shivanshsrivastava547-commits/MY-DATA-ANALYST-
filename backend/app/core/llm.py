from anthropic import Anthropic
from app.core.config import settings


def is_llm_configured() -> bool:
    if settings.LLM_PROVIDER == "bedrock":
        return bool(settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY)
    return bool(settings.ANTHROPIC_API_KEY)


def get_claude_client():
    if settings.LLM_PROVIDER == "bedrock":
        from anthropic import AnthropicBedrock
        return AnthropicBedrock(
            aws_access_key=settings.AWS_ACCESS_KEY_ID,
            aws_secret_key=settings.AWS_SECRET_ACCESS_KEY,
            aws_region=settings.AWS_REGION,
        )
    return Anthropic(api_key=settings.ANTHROPIC_API_KEY)
