import os
from psycopg_pool import ConnectionPool
from langgraph.checkpoint.postgres import PostgresSaver
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

def test_connection():
    print(f"Testing connection to: {DATABASE_URL}")
    pool = ConnectionPool(
        conninfo=DATABASE_URL,
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True},
        open=True,
    )
    print("Pool opened successfully.")
    try:
        with pool.connection() as conn:
            print(f"Connected: {conn}")
            checkpointer = PostgresSaver(pool)
            checkpointer.setup()
            print("PostgresSaver setup successful.")
    except Exception as e:
        print(f"Error: {e}")
    finally:
        pool.close()
        print("Pool closed.")

if __name__ == "__main__":
    test_connection()
