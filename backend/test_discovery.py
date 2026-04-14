from db import get_conn
from services.medicine_service import search_medicines, _discover_unknown_medicine

print("Discovering Zedex:")
res = _discover_unknown_medicine("zedex")
print("Discovery result:", res)

print("\nSearching Retinox:")
res2 = search_medicines("retinox")
print("Search result:", res2)
