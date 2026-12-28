# ────────────────────────────────────────────────────────────────────────────
# GnuKontrolR — Local validation targets
#
# Mirrors the CI pipeline so you can check before pushing.
# ────────────────────────────────────────────────────────────────────────────

.PHONY: help check-all lint-py lint-py-fix lint-sh lint-docker lint-js test compose-check build-test security-scan install-hooks

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2}'

check-all: compose-check lint-py lint-sh lint-docker lint-js test build-test ## Run all checks

# ── Docker Compose validation ──────────────────────────────────────────────
compose-check: ## Validate docker-compose.yml
	@echo "→ Validating docker-compose.yml..."
	docker compose --env-file .env.example config --quiet
	python3 .github/scripts/check_compose.py

# ── Python lint ────────────────────────────────────────────────────────────
lint-py: ## Lint Python backend with ruff
	@echo "→ Linting Python backend..."
	@command -v ruff >/dev/null 2>&1 || { echo "  ⚠  ruff not found — install with: pip install ruff"; exit 1; }
	cd backend && ruff check .
	cd backend && ruff format --check .
	@echo "  ✓ Python lint passed"

lint-py-fix: ## Auto-fix Python lint issues
	@command -v ruff >/dev/null 2>&1 || { echo "  ⚠  ruff not found"; exit 1; }
	cd backend && ruff check --fix .
	cd backend && ruff format .

# ── Tests ──────────────────────────────────────────────────────────────────
test: ## Run the backend tests
	cd backend && SECRET_KEY=local-test-key-0123456789abcdef0123456789 ENCRYPTION_KEY=local-test-key ENCRYPTION_SALT=local-test-salt \
		python3 -m pytest test_api.py test_backend.py

# ── Shell lint ─────────────────────────────────────────────────────────────
lint-sh: ## Lint shell scripts with shellcheck
	git ls-files -z '*.sh' | xargs -0 shellcheck -S error

# ── Dockerfile lint ────────────────────────────────────────────────────────
lint-docker: ## Lint Dockerfiles with hadolint (docker run)
	@echo "→ Linting Dockerfiles..."
	@command -v docker >/dev/null 2>&1 || { echo "  ⚠  docker not found"; exit 1; }
	@for df in backend/Dockerfile docker/opendkim/Dockerfile docker/localdns/Dockerfile docker/mediadump/Dockerfile docker/site-template/Dockerfile; do \
		echo "  → $$df"; \
		docker run --rm -i ghcr.io/hadolint/hadolint hadolint -t error - < "$$df" || exit 1; \
	done
	@echo "  ✓ Dockerfile lint complete"

# ── Frontend lint ──────────────────────────────────────────────────────────
lint-js: ## Lint frontend with ESLint
	@echo "→ Linting frontend..."
	@command -v npx >/dev/null 2>&1 || { echo "  ⚠  node/npx not found"; exit 1; }
	cd frontend && npm ci --silent && npm run lint
	@echo "  ✓ Frontend lint passed"

# ── Build test ─────────────────────────────────────────────────────────────
build-test: ## Build webpanel Docker image (no push)
	@echo "→ Building webpanel Docker image..."
	docker build -f backend/Dockerfile -t webpanel:ci-test .
	@echo "  ✓ Build successful"

# ── Security scan ──────────────────────────────────────────────────────────
security-scan: ## Run trivy filesystem scan (docker run)
	@echo "→ Scanning for vulnerabilities..."
	@command -v docker >/dev/null 2>&1 || { echo "  ⚠  docker not found"; exit 1; }
	docker run --rm -v .:/workspace aquasec/trivy:latest \
		fs --severity HIGH,CRITICAL --exit-code 0 /workspace
	@echo "  ✓ Security scan complete"

# ── Git hooks setup ────────────────────────────────────────────────────────
install-hooks: ## Install pre-commit hooks
	@echo "→ Installing pre-commit hook..."
	@mkdir -p .git/hooks
	@printf '#!/bin/sh\nmake check-all\n' > .git/hooks/pre-commit
	@chmod +x .git/hooks/pre-commit
	@echo "  ✓ Pre-commit hook installed (runs 'make check-all' on every commit)"
