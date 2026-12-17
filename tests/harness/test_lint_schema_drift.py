from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import lint_schema_drift as lsd


def test_normalize_path():
    assert lsd.normalize_path("/api/lots/{lotNumber}/traceability/") == "/lots/{param}/traceability"
    assert lsd.normalize_path("/api/compliance/ledger") == "/compliance/ledger"
    assert lsd.normalize_path("compliance/verify") == "/compliance/verify"
    assert lsd.normalize_path("/api") == "/"


def test_validate_openapi_refs_detects_dangling_refs():
    valid_spec = {
        "components": {
            "schemas": {
                "Item": {"type": "object"},
                "Order": {"type": "object", "properties": {"item": {"$ref": "#/components/schemas/Item"}}},
            }
        }
    }
    assert lsd.validate_openapi_refs(valid_spec, "VALID") == []

    broken_spec = {
        "components": {
            "schemas": {
                "Order": {"type": "object", "properties": {"item": {"$ref": "#/components/schemas/MissingType"}}},
            }
        }
    }
    errs = lsd.validate_openapi_refs(broken_spec, "BROKEN")
    assert len(errs) == 1
    assert "MissingType" in errs[0]


def test_check_openapi_equivalence_catches_method_and_property_drift():
    base = {
        "paths": {"/api/items": {"get": {"responses": {"200": {"description": "OK"}}}}},
        "components": {"schemas": {"Item": {"type": "object", "properties": {"id": {"type": "string"}}}}},
    }
    assert lsd.check_openapi_equivalence(base, base) == 0

    method_drift = {
        "paths": {"/api/items": {"post": {"responses": {"200": {"description": "OK"}}}}},
        "components": {"schemas": {"Item": {"type": "object", "properties": {"id": {"type": "string"}}}}},
    }
    assert lsd.check_openapi_equivalence(base, method_drift) >= 1

    prop_drift = {
        "paths": {"/api/items": {"get": {"responses": {"200": {"description": "OK"}}}}},
        "components": {"schemas": {"Item": {"type": "object", "properties": {"sku": {"type": "string"}}}}},
    }
    assert lsd.check_openapi_equivalence(base, prop_drift) >= 1


def test_rest_backend_differences_are_limited_to_expected_operations():
    webhook = "/api/webhooks/subscriptions"
    php_webhook = "/api/webhook-subscriptions"
    notification = "/api/notifications/{id}/read"
    express = {"paths": {webhook: {"get": {}, "post": {}}, notification: {"patch": {}}}}
    php = {"paths": {php_webhook: {"get": {}, "post": {}}, notification: {"post": {}}}}
    options = {
        "php_path_aliases": {php_webhook: webhook},
        "express_only": frozenset({("patch", notification)}),
        "php_only": frozenset({("post", notification)}),
    }
    assert lsd.check_openapi_equivalence(express, php, **options) == 0

    php["paths"][notification]["delete"] = {}
    assert lsd.check_openapi_equivalence(express, php, **options) == 1
    del php["paths"][notification]["delete"]

    del php["paths"][php_webhook]["post"]
    assert lsd.check_openapi_equivalence(express, php, **options) == 1
    php["paths"][php_webhook]["post"] = {}

    php["paths"][webhook] = php["paths"].pop(php_webhook)
    assert lsd.check_openapi_equivalence(express, php, **options) == 1


def test_extra_component_does_not_hide_drift_in_shared_schemas():
    express = {"components": {"schemas": {
        "Shared": {"properties": {"before": {"type": "string"}}},
        "ExpressOnly": {"type": "object"},
    }}}
    php = {"components": {"schemas": {"Shared": {"properties": {"after": {"type": "string"}}}}}}
    assert lsd.check_openapi_equivalence(express, php) == 1


def test_extract_python_fastapi_routes_and_live_parity(tmp_path):
    sample = tmp_path / "sample_router.py"
    sample.write_text(
        "from fastapi import APIRouter\n"
        "router = APIRouter(prefix='/api/v1')\n"
        "@router.get('/items/{item_id}')\n"
        "async def get_item(item_id: str):\n"
        "    return {}\n",
        encoding="utf-8",
    )
    discovered = lsd.extract_python_fastapi_routes(str(tmp_path))
    assert ("get", "/v1/items/{param}") in discovered

    # Live check against python-ddd-inventory/src/presentation
    py_pres = ROOT / "python-ddd-inventory" / "src" / "presentation"
    assert lsd.check_python_route_parity(str(py_pres)) == 0

    # Negative check when a required route is missing
    assert lsd.check_python_route_parity(str(tmp_path), required_routes={("post", "/nonexistent")}) == 1


def test_extract_express_and_php_mounted_routes_and_live_parity(tmp_path):
    # Synthetic Express/Fastify plugin + index.ts
    routes_dir = tmp_path / "routes"
    routes_dir.mkdir()
    (routes_dir / "items.ts").write_text(
        "export default async function(fastify: any) { fastify.get('/:id', async () => {}); }\n",
        encoding="utf-8",
    )
    index_ts = tmp_path / "index.ts"
    index_ts.write_text(
        "import itemsRoutes from './routes/items';\n"
        "app.register(itemsRoutes, { prefix: '/api/items' });\n",
        encoding="utf-8",
    )
    assert ("get", "/items/{param}") in lsd.extract_express_routes(str(index_ts))
    assert lsd.check_express_route_parity(str(index_ts), required_routes={("get", "/items/{param}")}) == 0
    assert lsd.check_express_route_parity(str(index_ts), required_routes={("post", "/missing")}) == 1

    # Synthetic PHP front controller
    index_php = tmp_path / "index.php"
    index_php.write_text(
        "<?php\n"
        "if ($method === 'GET' && $uri === '/api/webhook-subscriptions') {}\n"
        "if ($method === 'POST' && preg_match('#^/api/items/([^/]+)/lock$#', $uri, $m)) {}\n",
        encoding="utf-8",
    )
    php_discovered = lsd.extract_php_routes(str(index_php))
    assert ("get", "/webhooks/subscriptions") in php_discovered
    assert ("post", "/items/{param}/lock") in php_discovered
    assert lsd.check_php_route_parity(str(index_php), required_routes={("post", "/items/{param}/lock")}) == 0
    assert lsd.check_php_route_parity(str(index_php), required_routes={("delete", "/missing")}) == 1

    # Live checks against js-ddd-inventory and php-ddd-inventory
    assert lsd.check_express_route_parity(str(ROOT / "js-ddd-inventory/src/index.ts")) == 0
    assert lsd.check_php_route_parity(str(ROOT / "php-ddd-inventory/public/index.php")) == 0


def test_check_graphql_coverage_and_client_coverage():
    openapi = {"components": {"schemas": {"Product": {}, "JournalEntry": {}}}, "paths": {"/api/products": {}}}
    valid_gql = """
    type Product @key(fields: "id") { id: ID! }
    type ProductVariant @key(fields: "id") { sku: String! }
    type JournalEntry { id: ID! }
    type SerializedItem { serialNumber: String! }
    type InventoryItem { quantity: Int! }
    """
    assert lsd.check_graphql_coverage(valid_gql, openapi) == 0
    assert lsd.check_graphql_coverage("type OnlyOne { id: ID! }", openapi) == 1

    valid_client = "export interface InventoryClient { getProducts(): Promise<void>; }"
    assert lsd.check_client_coverage(valid_client, openapi) == 0
    assert lsd.check_client_coverage("export const x = 1;", openapi) == 1
