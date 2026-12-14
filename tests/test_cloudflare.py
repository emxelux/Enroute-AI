
import os

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

load_dotenv()

llm = ChatOpenAI(
    model="@cf/openai/gpt-oss-20b",
    base_url=(
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{os.getenv('CLOUDFLARE_ACCOUNT_ID')}/ai/v1"
    ),
    api_key=os.getenv("CLOUDFLARE_API_TOKEN"),
    temperature=0,
    max_tokens=2048,
)

response = llm.invoke(
    "Explain why IATA airport codes are useful to a travel booking system."
)

print("ANSWER:", response.content)
print("FINISH REASON:", response.response_metadata.get("finish_reason"))
print("TOKEN USAGE:", response.usage_metadata)
