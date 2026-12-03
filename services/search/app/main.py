from .api import create_app
from .config import Settings
from .llm import OpenAICompatibleChatCompletionProvider
from .provider import SentenceTransformerQueryProvider
from .repository import SearchRepository, create_search_pool


settings = Settings.from_env()
repository = SearchRepository(pool=create_search_pool(settings))
provider = SentenceTransformerQueryProvider(
    settings.embedding,
    settings.sentence_transformers_home,
)
chat_provider = (
    OpenAICompatibleChatCompletionProvider(settings.llm)
    if settings.llm is not None
    else None
)
app = create_app(settings, repository, provider, chat_provider)
