import os
from dotenv import load_dotenv

load_dotenv()
from google import genai
from google.genai import types

def test_search():
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    prompt = "Search tata1mg.com for Paracetamol 500 tablet and tell me the manufacturer and price."
    
    try:
        config = types.GenerateContentConfig(
            max_output_tokens=500,
            temperature=0.2,
            tools=[{"googleSearch": {}}]
        )
        resp = client.models.generate_content(
            model="gemini-2.5-flash-lite",
            contents=prompt,
            config=config,
        )
        print("Success 1!")
    except Exception as e:
        print("Error 1:", type(e), str(e))
        
    try:
        config2 = types.GenerateContentConfig(
            max_output_tokens=500,
            temperature=0.2,
            tools=[types.Tool(google_search=types.GoogleSearch())]
        )
        resp = client.models.generate_content(
            model="gemini-2.5-flash-lite",
            contents=prompt,
            config=config2,
        )
        print("Success 2!")
    except Exception as e2:
        print("Error 2:", type(e2), str(e2))

if __name__ == "__main__":
    test_search()
