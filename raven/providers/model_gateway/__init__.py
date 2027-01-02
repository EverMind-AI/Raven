"""Execution-machine HTTP entry point for the model gateway."""

from raven.providers.model_gateway.ingress import ModelGateway

__all__ = ["ModelGateway"]
