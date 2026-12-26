"""Break the demo shop on purpose: python shop/break.py wrong-db-address | stop-db | delete-products"""
import subprocess
import sys

FAILURES = {
    "wrong-db-address": [
        ["docker", "exec", "-u", "root", "shop-web", "sed", "-i", 's/"db_host": "db"/"db_host": "db-old"/', "/app/settings.json"],
        ["docker", "restart", "shop-web"],
    ],
    "stop-db": [["docker", "stop", "shop-db"]],
    "delete-products": [["docker", "exec", "shop-db", "psql", "-U", "shop", "-c", "DROP TABLE products"]],
}

if len(sys.argv) != 2 or sys.argv[1] not in FAILURES:
    sys.exit(f"Usage: python shop/break.py {' | '.join(FAILURES)}")
for command in FAILURES[sys.argv[1]]:
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
print(f"Broke the shop: {sys.argv[1]}")
