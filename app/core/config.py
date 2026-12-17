from dotenv import load_dotenv
import os

load_dotenv()

class Settings:
    GEMINI_API_KEY = os.getenv('GEMINI_API_KEY')
    TMDB_API_KEY = os.getenv('TMDB_API_KEY')

settings = Settings()