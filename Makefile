# Package changes rebuild an image. Configuration changes recreate a container.
PYTHON ?= python3
UV ?= uv
DOCKER_COMPOSE ?= docker compose
IMAGE ?= medre:local
ADAPTERS ?= all
SOURCE ?= git
# Extra build options, e.g. --sources /path/to/sources.yaml or --local matrix=../fork.
BUILD_OPTIONS ?=
export MEDRE_IMAGE := $(IMAGE)

.PHONY: help build build-nocache pull run stop logs shell check adapters verify k8s-validate k8s-render clean
help:
	@echo 'build [ADAPTERS="matrix meshtastic" SOURCE=git|index BUILD_OPTIONS="..."]'
	@echo 'pull run stop logs shell check adapters verify clean (clean retains state)'
	@echo 'k8s-validate k8s-render (Docker-based Helm chart validation (uv-managed Python))'
build:
	$(PYTHON) scripts/docker/build.py --tag "$(IMAGE)" --adapters "$(ADAPTERS)" --source "$(SOURCE)" $(BUILD_OPTIONS)
build-nocache:
	$(MAKE) build BUILD_OPTIONS="$(BUILD_OPTIONS) --no-cache"
pull:
	$(DOCKER_COMPOSE) pull
run:
	$(DOCKER_COMPOSE) up -d --force-recreate
stop:
	$(DOCKER_COMPOSE) stop
logs:
	$(DOCKER_COMPOSE) logs -f --tail=100
shell:
	$(DOCKER_COMPOSE) run --rm --no-deps --entrypoint sh medre
check:
	$(DOCKER_COMPOSE) run --rm --no-deps medre config check
adapters:
	$(DOCKER_COMPOSE) run --rm --no-deps medre adapters
verify:
	docker run --rm --network none --read-only --tmpfs /tmp --entrypoint python "$(IMAGE)" /opt/verify-image.py
k8s-validate:
	$(UV) run --locked python scripts/k8s/validate_chart.py
k8s-render:
	$(UV) run --locked python scripts/k8s/validate_chart.py --render-only
clean:
	$(DOCKER_COMPOSE) down
