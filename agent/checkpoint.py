"""PostgreSQL checkpointer for the agent (settings come from environment variables)."""
import os
from contextlib import contextmanager
from urllib.parse import quote

from dotenv import load_dotenv
from langgraph.checkpoint.postgres import PostgresSaver

load_dotenv()


def postgres_uri() -> str:
    """Build the connection URI from the same variables as Django."""
    user = quote(os.environ.get("POSTGRES_USER", "postgres"), safe="")
    password = quote(os.environ.get("POSTGRES_PASSWORD", "postgres"), safe="")
    host = os.environ.get("POSTGRES_HOST", "127.0.0.1")
    port = os.environ.get("POSTGRES_PORT", "5432")
    db = os.environ.get("POSTGRES_DB", "tunisovereign_db")
    return f"postgresql://{user}:{password}@{host}:{port}/{db}"


@contextmanager
def get_checkpointer():
    """Open a PostgresSaver and make sure its tables exist."""
    with PostgresSaver.from_conn_string(postgres_uri()) as saver:
        saver.setup()  # creates the checkpoint tables if they do not exist yet
        yield saver


if __name__ == "__main__":
    with get_checkpointer() as saver:
        print("PostgresSaver OK:", type(saver).__name__)