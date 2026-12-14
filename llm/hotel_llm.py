from tools.hotel_tool import search_hotels
from llm.provider import create_chat_model


llm = create_chat_model("hotel", "openai/gpt-oss-120b")

hotel_llm = llm.bind_tools([search_hotels])