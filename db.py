import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()

try:
    conn = psycopg2.connect(
        host=os.getenv("DB_HOST"),
        port=os.getenv("DB_PORT", 5432),
        dbname=os.getenv("DB_NAME", "postgres"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD"),
        sslmode="require",
        connect_timeout=10,
    )
    with conn.cursor() as cur:
        cur.execute("SELECT version(), current_database(), current_user;")
        print("Connected!")
        print(cur.fetchone())
    conn.close()
except Exception as e:
    print("Connection failed:")
    print(e)