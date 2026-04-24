from pathlib import Path
from dotenv import load_dotenv
load_dotenv(dotenv_path=Path(__file__).parent / '.env')
import os, asyncpg

async def create_pool():
    return await asyncpg.create_pool(
        host=os.getenv("PGHOST","127.0.0.1"),
        port=int(os.getenv("PGPORT","5432")),
        user=os.getenv("PGUSER","drivee_readonly"),
        password=os.getenv("PGPASSWORD",""),
        database=os.getenv("PGDATABASE","drivee_db"),
        min_size=1, max_size=10,
        command_timeout=15,
        max_inactive_connection_lifetime=30,
    )
