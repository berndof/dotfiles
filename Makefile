SHELL := /usr/bin/env bash
DOTS  := ./bin/dots

ifneq ($(filter status-json doctor-json,$(MAKECMDGOALS)),)
MAKEFLAGS += --no-print-directory
endif

.PHONY: help status status-json diff collect apply profile check-update update theme doctor doctor-json bench backup bootstrap fonts packages cli test

help: ## Show available make targets
	@awk 'BEGIN {FS = ":.*##"; printf "\n\033[1;35mdotfiles Makefile\033[0m\n\n"} /^[a-zA-Z_-]+:.*?##/ { printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2 } END {printf "\n"}' $(MAKEFILE_LIST)

status: ## Compare live system (~/) vs repository configs
	@$(DOTS) status

status-json: ## Emit Sync/Drift Contract v1 status JSON to stdout
	@$(DOTS) status --json

diff: ## Show unified diff between repository and live configs
	@$(DOTS) diff

collect: ## Capture live configs from ~/ into repository
	@$(DOTS) collect

apply: ## Apply repository configs to ~/ (with auto-backup)
	@$(DOTS) apply

profile: ## Select or inspect active machine profile (desktop/wsl/server/minimal)
	@$(DOTS) profile

check-update: ## Check upstream repository for new commits
	@$(DOTS) check-update

update: ## Pull latest from origin and apply active profile configs
	@$(DOTS) update

theme: ## List available Konsole colorschemes and Zsh prompts
	@$(DOTS) theme list

doctor: ## Audit installed CLI tools, fonts, Zinit & secret hygiene
	@$(DOTS) doctor

doctor-json: ## Emit Sync/Drift Contract v1 doctor JSON to stdout
	@$(DOTS) doctor --json

test: ## Run isolated Sync/Drift tests and shell syntax checks
	bash -n bin/dots install.sh
	PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py' -v

bench: ## Benchmark interactive Zsh startup time (5 runs)
	@$(DOTS) bench 5

backup: ## List automatic backups created before apply
	@$(DOTS) backup list

bootstrap: ## Run full environment bootstrap (packages + CLI + fonts + apply)
	@./install.sh --all

packages: ## Install OS packages (zsh, eza, fzf, direnv, micro, btop, gh, fastfetch)
	@./install.sh --packages

cli: ## Install modern CLI tools (zinit, zoxide, atuin, starship, uv)
	@./install.sh --cli

fonts: ## Install JetBrainsMono Nerd Font
	@./install.sh --fonts
