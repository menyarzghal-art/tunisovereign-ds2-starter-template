"""PostgreSQL checkpointer for the agent (settings come from environment variables)."""
import os
import threading
from contextlib import contextmanager
from urllib.parse import quote

from dotenv import load_dotenv
from langgraph.checkpoint.postgres import PostgresSaver

load_dotenv()

# setup() creates the checkpoint tables. Two agent runs started at the same time (two CRITICAL
# events in one gRPC stream) used to call it in parallel and PostgreSQL refused the second
# CREATE TABLE (UniqueViolation): that run silently fell back to MemorySaver and could no longer
# be resumed by an auditor. We now run setup() once per process, under a lock.
_setup_lock = threading.Lock()
_setup_done = False


def postgres_uri() -> str:
    """Build the connection URI from the same variables as Django."""
    user = quote(os.environ.get("POSTGRES_USER", "postgres"), safe="")
    password = quote(os.environ.get("POSTGRES_PASSWORD", "postgres"), safe="")
    host = os.environ.get("POSTGRES_HOST", "127.0.0.1")
    port = os.environ.get("POSTGRES_PORT", "5432")
    db = os.environ.get("POSTGRES_DB", "pharmasovereign_db")
    return f"postgresql://{user}:{password}@{host}:{port}/{db}"


def _ensure_setup(saver: PostgresSaver) -> None:
    """Create the checkpoint tables once per process (thread-safe)."""
    global _setup_done
    if _setup_done:
        return
    with _setup_lock:
        if not _setup_done:
            saver.setup()
            _setup_done = True


@contextmanager
def get_checkpointer():
    """Open a PostgresSaver and make sure its tables exist."""
    with PostgresSaver.from_conn_string(postgres_uri()) as saver:
        _ensure_setup(saver)
        yield saver


if __name__ == "__main__":
    with get_checkpointer() as saver:
        print("PostgresSaver OK:", type(saver).__name__)
