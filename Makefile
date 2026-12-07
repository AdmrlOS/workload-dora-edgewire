# Optional machine-local overrides. Never put credentials in this file.
-include local.mk

.DEFAULT_GOAL := help
PYTHON ?= python3
EDGEWIRE ?= ../edgewire
ADMRL ?= admrl
ADMRL_API ?= https://api-stg.admrl.co
ifeq ($(ADMRL_API),https://api-stg.admrl.co)
STAGING_ORG := 2ba57f70-7a57-4a77-8427-1c394bc156cb
STAGING_DEVICE := a08a57ef-0f35-4b1e-9292-0bd07ef15844
ADMRL_CONFIG_DIR ?= $(HOME)/.config/admrl-staging
ADMRL_EDGEWIRE_TRUST ?= $(ADMRL_CONFIG_DIR)/edgewire-trust.json
export ADMRL_CONFIG_DIR ADMRL_EDGEWIRE_TRUST
endif
export ADMRL_API
ORG ?= $(or $(ADMRL_ORG),$(STAGING_ORG))
DEVICE ?= $(or $(ADMRL_DEVICE),$(STAGING_DEVICE))
HTTP_LISTEN ?= 127.0.0.1:18150
QUIC_LISTEN ?= 127.0.0.1:18151
FOXGLOVE_LISTEN ?= 127.0.0.1:18771
FOXGLOVE_LAYOUT_ID ?=

.PHONY: help client run rebuild foxglove

help:
	@printf '%s\n' 'make run       Open the Dora dashboard and Foxglove on the staging Orin Nano' 'make client    Build the operator client without opening either viewer' 'make rebuild   Rebuild the operator client' 'make foxglove  Open a standalone CLI forward for Foxglove'

client:
	@$(PYTHON) edgewire-client/run.py --edgewire "$(EDGEWIRE)" --build-only

run:
	@test -n "$(ORG)" -a -n "$(DEVICE)" || { echo 'Set ORG and DEVICE when using another Admiral API.'; exit 2; }
	@$(PYTHON) edgewire-client/run.py --edgewire "$(EDGEWIRE)" -- -admrl "$(ADMRL)" -api "$(ADMRL_API)" -org "$(ORG)" -device "$(DEVICE)" -dev-http "$(HTTP_LISTEN)" -listen "$(QUIC_LISTEN)" -foxglove-listen "$(FOXGLOVE_LISTEN)" -foxglove-layout-id "$(FOXGLOVE_LAYOUT_ID)" $(ARGS)

rebuild:
	@$(PYTHON) edgewire-client/run.py --edgewire "$(EDGEWIRE)" --rebuild --build-only

foxglove:
	@test -n "$(ORG)" -a -n "$(DEVICE)" || { echo 'Set ORG and DEVICE when using another Admiral API.'; exit 2; }
	@echo 'Keep this terminal open and connect Foxglove to ws://$(FOXGLOVE_LISTEN).'
	@$(ADMRL) edgewire forward --api "$(ADMRL_API)" --org "$(ORG)" "$(DEVICE)" foxglove "$(FOXGLOVE_LISTEN)"
