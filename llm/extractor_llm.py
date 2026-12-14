from langchain.chat_models import init_chat_model
import os
from dotenv import load_dotenv

load_dotenv()


extract_llm = init_chat_model(
    "groq:qwen/qwen3.8-27b", max_tokens=800, timeout=90, max_retries=1
)

