"""CFDP plugin client (vendor lib/cfdp.py) - the surface this yard flies.

The module itself rides Script Runner's PYTHONPATH via the CFDP plugin gem;
the yard venv has no copy, so this stub declares the contract instead of
leaving the import unchecked. Keep it aligned with lib/cfdp.py in
vendor/openc3-cosmos-cfdp when the plugin is bumped.
"""

from typing import Any, overload

@overload
def cfdp_put(
    destination_entity_id: int,
    source_file_name: str | None = None,
    destination_file_name: str | None = None,
    closure_requested: str | None = None,
    transmission_mode: str | None = None,
    filestore_requests: list[dict[str, str]] | None = None,
    fault_handler_overrides: list[dict[str, Any]] | None = None,
    flow_label: int | None = None,
    segmentation_control: str = "NOT_PRESERVED",
    messages_to_user: list[dict[str, Any]] | None = None,
    remote_entity_id: int | None = None,
    timeout: None = None,
    api_timeout: float = 5,
    microservice_name: str = "CFDP",
    prefix: str = "/cfdp",
    schema: str = "http",
    hostname: str | None = None,
    port: int = 2905,
    url: str | None = None,
    scope: str = "DEFAULT",
) -> str: ...
@overload
def cfdp_put(
    destination_entity_id: int,
    source_file_name: str | None = None,
    destination_file_name: str | None = None,
    closure_requested: str | None = None,
    transmission_mode: str | None = None,
    filestore_requests: list[dict[str, str]] | None = None,
    fault_handler_overrides: list[dict[str, Any]] | None = None,
    flow_label: int | None = None,
    segmentation_control: str = "NOT_PRESERVED",
    messages_to_user: list[dict[str, Any]] | None = None,
    remote_entity_id: int | None = None,
    timeout: float = 600,
    api_timeout: float = 5,
    microservice_name: str = "CFDP",
    prefix: str = "/cfdp",
    schema: str = "http",
    hostname: str | None = None,
    port: int = 2905,
    url: str | None = None,
    scope: str = "DEFAULT",
) -> tuple[str, dict[str, Any]]: ...
