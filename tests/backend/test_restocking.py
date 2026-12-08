"""
Tests for restocking: forecast pricing fields and the restocking-orders endpoints.
"""
from datetime import datetime, timedelta

import pytest

import main


@pytest.fixture(autouse=True)
def reset_restocking_orders():
    """Restocking orders are stored in module memory; isolate every test from the others."""
    main.restocking_orders.clear()
    yield
    main.restocking_orders.clear()


@pytest.fixture
def forecasts(client):
    """Demand forecasts keyed by SKU, as the API serves them."""
    return {f["item_sku"]: f for f in client.get("/api/demand").json()}


class TestForecastRestockFields:
    """Forecasts carry the price and lead time that restocking depends on."""

    def test_forecasts_have_unit_cost_and_lead_time(self, forecasts):
        assert forecasts, "expected demand forecasts"
        for forecast in forecasts.values():
            assert isinstance(forecast["unit_cost"], (int, float))
            assert forecast["unit_cost"] > 0
            assert isinstance(forecast["lead_time_days"], int)
            assert forecast["lead_time_days"] > 0


class TestCreateRestockingOrder:
    """Test suite for POST /api/restocking-orders."""

    def test_create_order_returns_201_with_server_prices(self, client, forecasts):
        payload = {
            "budget": 100000,
            "items": [
                {"item_sku": "WDG-001", "quantity": 450},
                {"item_sku": "FLT-405", "quantity": 950},
            ],
        }
        response = client.post("/api/restocking-orders", json=payload)
        assert response.status_code == 201

        order = response.json()
        expected_total = round(
            450 * forecasts["WDG-001"]["unit_cost"] + 950 * forecasts["FLT-405"]["unit_cost"], 2
        )
        assert order["total_cost"] == pytest.approx(expected_total)
        assert order["budget"] == 100000
        assert order["status"] == "Submitted"
        assert order["order_number"].startswith("RST-")
        assert len(order["items"]) == 2
        for line in order["items"]:
            forecast = forecasts[line["item_sku"]]
            assert line["item_name"] == forecast["item_name"]
            assert line["unit_cost"] == forecast["unit_cost"]
            assert line["line_total"] == pytest.approx(line["quantity"] * forecast["unit_cost"])

    def test_order_lead_time_is_slowest_line(self, client, forecasts):
        skus = ["WDG-001", "MTR-304", "FLT-405"]
        payload = {"budget": 100000, "items": [{"item_sku": s, "quantity": 1} for s in skus]}
        order = client.post("/api/restocking-orders", json=payload).json()

        expected_lead = max(forecasts[s]["lead_time_days"] for s in skus)
        assert order["lead_time_days"] == expected_lead

        submitted = datetime.fromisoformat(order["submitted_date"])
        expected_delivery = datetime.fromisoformat(order["expected_delivery"])
        assert expected_delivery - submitted == timedelta(days=expected_lead)

    def test_order_numbers_increment(self, client):
        payload = {"budget": 1000, "items": [{"item_sku": "FLT-405", "quantity": 1}]}
        first = client.post("/api/restocking-orders", json=payload).json()
        second = client.post("/api/restocking-orders", json=payload).json()
        assert first["order_number"] != second["order_number"]
        assert first["order_number"].endswith("0001")
        assert second["order_number"].endswith("0002")

    def test_order_exactly_at_budget_is_accepted(self, client, forecasts):
        budget = round(10 * forecasts["FLT-405"]["unit_cost"], 2)
        payload = {"budget": budget, "items": [{"item_sku": "FLT-405", "quantity": 10}]}
        assert client.post("/api/restocking-orders", json=payload).status_code == 201

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"budget": 100, "items": [{"item_sku": "MTR-304", "quantity": 10}]}, id="over-budget"),
            pytest.param({"budget": 100000, "items": [{"item_sku": "NOPE-999", "quantity": 1}]}, id="unknown-sku"),
            pytest.param({"budget": 100000, "items": []}, id="empty-items"),
            pytest.param({"budget": 100000, "items": [{"item_sku": "WDG-001", "quantity": 0}]}, id="zero-quantity"),
            pytest.param({"budget": 100000, "items": [{"item_sku": "WDG-001", "quantity": -5}]}, id="negative-quantity"),
        ],
    )
    def test_invalid_orders_return_400(self, client, payload):
        response = client.post("/api/restocking-orders", json=payload)
        assert response.status_code == 400
        assert "detail" in response.json()
        # A rejected order must not be stored
        assert client.get("/api/restocking-orders").json() == []

    def test_missing_fields_return_422(self, client):
        response = client.post("/api/restocking-orders", json={"items": []})
        assert response.status_code == 422


class TestGetRestockingOrders:
    """Test suite for GET /api/restocking-orders."""

    def test_empty_by_default(self, client):
        response = client.get("/api/restocking-orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_newest_order_first(self, client):
        for sku in ["WDG-001", "GSK-203"]:
            client.post(
                "/api/restocking-orders",
                json={"budget": 100000, "items": [{"item_sku": sku, "quantity": 1}]},
            )
        orders = client.get("/api/restocking-orders").json()
        assert len(orders) == 2
        assert orders[0]["items"][0]["item_sku"] == "GSK-203"
        assert orders[1]["items"][0]["item_sku"] == "WDG-001"
