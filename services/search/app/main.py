import psycopg

from .api import create_app
from .config import Settings
from .provider import SentenceTransformerQueryProvider
from .repository import SearchRepository


settings = Settings.from_env()
repository = SearchRepository(
    lambda: psycopg.connect(settings.database_url)
)
provider = SentenceTransformerQueryProvider(
    settings.embedding,
    settings.sentence_transformers_home,
)
app = create_app(settings, repository, provider)
