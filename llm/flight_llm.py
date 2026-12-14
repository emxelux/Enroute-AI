from tools.flight_tool import search_flight, book_flight
from llm.provider import create_chat_model


llm = create_chat_model("flight", "openai/gpt-oss-120b")

flight_llm = llm.bind_tools([search_flight, book_flight])