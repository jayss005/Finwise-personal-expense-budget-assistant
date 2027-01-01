import os
from dotenv import load_dotenv
from crewai import LLM

load_dotenv()

DEFAULT_LLM_MODEL = "gemini/gemini-3.5-flash-lite"


def get_model_name() -> str:
    value = os.getenv("LLM_MODEL")
    if value is None:
        return DEFAULT_LLM_MODEL
    stripped = value.strip()
    return stripped or DEFAULT_LLM_MODEL


def get_llm():
    return LLM(
        model=get_model_name(),
        api_key=os.getenv("GEMINI_API_KEY"),
        temperature=0.2
    )