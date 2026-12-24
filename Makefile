PACKAGE_NAME = mediatools
PACKAGE_SRC = src/$(PACKAGE_NAME)



################################## building ##################################
install:
	uv pip install -e . --native-tls


uninstall:
	pip uninstall $(PACKAGE_NAME)


################################## Compiling Examples ##################################
EXAMPLE_NOTEBOOK_FOLDER = examples

examples:
	-jupyter nbconvert --to markdown $(EXAMPLE_NOTEBOOK_FOLDER)/*.ipynb
	-mv $(EXAMPLE_NOTEBOOK_FOLDER)/*.md $(MKDOCS_FOLDER)

################################## Testing ##################################

test:
	#uv run pytest tests/test_ffmpeg_clean.py
	uv run pytest tests/test_ffmpeg_interface.py
	uv run pytest tests/test_image_processing.py
	uv run pytest tests/test_media_management.py
	uv run --group api pytest tests/test_api.py tests/test_fileops.py tests/test_libraries.py

# Job tests need a disposable MongoDB (never point this at a real database).
TEST_MONGODB_URL ?= mongodb://127.0.0.1:27099

test_jobs:
	TEST_MONGODB_URL=$(TEST_MONGODB_URL) uv run --group api pytest tests/test_jobs.py tests/test_media_jobs.py

# mongo:8 refuses to start on Linux >= 6.19; apparmor=unconfined is needed on this host's Docker.
test_mongo_up:
	docker run -d --rm --name mt-test-mongo --ulimit nofile=64000:64000 --security-opt apparmor=unconfined -p 127.0.0.1:27099:27017 mongo:7

test_mongo_down:
	docker rm -f mt-test-mongo



################################## API Server ##################################
.PHONY: serve_osiris serve_dwhost serve_gopro worker docker_osiris docker_dwhost docker_gopro

serve_osiris: SERVE_ROOT = /Users/devin/Movies/site
serve_osiris: SERVE_THUMBS = /Users/devin/Movies/site_thumbs
serve_osiris: SERVE_DB = mediatools
serve_osiris: SERVE_PORT = 8000
serve_osiris: SERVE_COPY_ROOTS = /Users/devin
serve_osiris: SERVE_SUDO = 

serve_dwhost: SERVE_ROOT = /mnt/hdd-b/.sys/
serve_dwhost: SERVE_THUMBS = /mnt/hdd-b/.dwhelper_thumbs/
serve_dwhost: SERVE_DB = dwhost
serve_dwhost: SERVE_PORT = 6969
serve_dwhost: SERVE_COPY_ROOTS = /mnt/hdd-b/
serve_dwhost: SERVE_SUDO = 

serve_gopro: SERVE_ROOT = /mnt/hdd-a/gopro/gopro_raw_organized
serve_gopro: SERVE_THUMBS = /mnt/hdd-a/gopro/gopro_raw_organized_thumbs
serve_gopro: SERVE_DB = gopro
serve_gopro: SERVE_PORT = 8000
serve_gopro: SERVE_COPY_ROOTS =
serve_gopro: SERVE_LIBRARY_ROOTS = /mnt/hdd-a/gopro

# SERVE_COPY_ROOTS: space-separated dirs that move jobs may read from (empty disables move jobs).
# SERVE_LIBRARY_ROOTS: space-separated dirs that libraries may be added from, besides the root and copy roots.
# SERVE_WORKERS: jobs run at once (default 4).
# SERVE_SUDO=sudo runs the server as root using the venv Python directly (not `uv run`, which would
# leave root-owned files in .venv and uv's cache). No bytecode is written so the repo stays user-owned.
serve_osiris serve_dwhost serve_gopro:
	$(if $(SERVE_SUDO),$(SERVE_SUDO) env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python,uv run --group api --extra transcribe --extra vision python) -m apps.api \
		--root-path "$(SERVE_ROOT)" \
		--thumb-path "$(SERVE_THUMBS)" \
		--database-name $(SERVE_DB) \
		$(foreach r,$(SERVE_COPY_ROOTS),--copy-source-root "$(r)") \
		$(foreach r,$(SERVE_LIBRARY_ROOTS),--library-root "$(r)") \
		$(if $(SERVE_WORKERS),--worker-concurrency $(SERVE_WORKERS)) \
		--port $(SERVE_PORT)


worker:
	uv run --group api --extra transcribe --extra vision python -m apps.worker

api_serve:
	uv run --group api --extra transcribe --extra vision uvicorn apps.api.main:app --reload

docker_build:
	docker buildx inspect mediatools >/dev/null 2>&1 || \
		docker buildx create --name mediatools --driver docker-container --bootstrap
	docker buildx build --builder mediatools --load -t mediatools-api .

docker_up: docker_build
	docker compose up -d --no-build

docker_osiris: docker_build
	docker compose -f compose.osiris.yaml up -d --no-build

docker_dwhost: docker_build
	docker compose -f compose.dwhost.yaml up -d --no-build

docker_gopro: docker_build
	docker compose -f compose.gopro.yaml up -d --no-build


################################## MKDocs-Material Documentation Website Generation ##################################
# https://squidfunk.github.io/mkdocs-material/
MKDOCS_FOLDER = docs

# https://squidfunk.github.io/mkdocs-material/publishing-your-site/
mkdocs_deploy:
	mkdocs gh-deploy --force

# https://squidfunk.github.io/mkdocs-material/creating-your-site/
mkdocs_serve:
	mkdocs serve -a localhost:8080

mkdocs_build:
	mkdocs build

# https://squidfunk.github.io/mkdocs-material/getting-started/
mkdocs_setup:
	-pip install mkdocs
	-pip install mkdocs-material
	mkdocs new .
