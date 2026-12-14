from datetime import datetime as dt
from langchain_core.tools import tool

@tool
def get_today_date() -> str:
    """Get and return today's date in YYYY-MM-DD format"""
    today = dt.now().strftime("%Y-%m-%d")
    return today
