import requests
import json

def fetch_alternatives_from_1mg(salt_composition: str):
    url = f"https://www.1mg.com/api/v1/search/autocomplete?name={salt_composition}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Accept": "application/json",
    }
    response = requests.get(url, headers=headers)
    try:
        data = response.json()
        results = data.get("results", [])
        drugs = [r for r in results if r.get("type") in ("drug", "allopathy")]
        print(f"Salt: {salt_composition} found {len(drugs)} drugs.")
        for d in drugs[:5]:
            print(d.get("name"), d.get("url_path"))
    except Exception as e:
        print("Error", e)

if __name__ == "__main__":
    fetch_alternatives_from_1mg("Paracetamol 500mg")
    fetch_alternatives_from_1mg("Amlodipine 5mg")
