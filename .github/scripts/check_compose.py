"""Check docker-compose.yml: unique container names, no privileged containers."""

import sys

import yaml

with open("docker-compose.yml") as f:
    services = yaml.safe_load(f)["services"]

errors, names = [], {}
for service, config in services.items():
    name = config.get("container_name", service)
    if name in names:
        errors.append(f"{service} and {names[name]} have the same container_name: {name}")
    names[name] = service
    if config.get("privileged"):
        errors.append(f"{service} is privileged")
    for key in ("restart", "cap_drop"):
        if not config.get(key):
            print(f"warning: {service} has no {key}")

print("\n".join(f"error: {e}" for e in errors) or f"{len(services)} services checked")
sys.exit(bool(errors))
