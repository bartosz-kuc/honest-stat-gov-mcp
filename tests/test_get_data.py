# SPDX-FileCopyrightText: 2026 Bartosz Kuć
# SPDX-License-Identifier: MIT
"""Offline tests for get_data request building (no network: requests.get is mocked)."""

import asyncio
import importlib.util
import json
from pathlib import Path
from unittest import TestCase, main, mock

import requests

_SERVER_PATH = Path(__file__).resolve().parent.parent / "server.py"
_spec = importlib.util.spec_from_file_location("server", _SERVER_PATH)
server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(server)


def _response(payload, status=200):
    resp = mock.Mock()
    resp.status_code = status
    resp.url = "https://example.invalid"
    resp.json.return_value = payload
    if status >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"{status} Error", response=resp)
    return resp


def _by_unit(unit_id, name, values):
    return {
        "totalRecords": 1 if values is not None else 0,
        "unitId": unit_id,
        "unitName": name,
        "aggregateId": 1,
        "results": [] if values is None else [
            {"id": 60559, "measureUnitId": 26, "lastUpdate": None, "values": values}
        ],
    }


def _call(arguments):
    content = asyncio.run(server._call_tool("get_data", arguments))
    return json.loads(content[0].text)


class GetDataRequestTests(TestCase):
    def setUp(self):
        patcher = mock.patch.object(server, "UNIT_REQUEST_INTERVAL", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unit_ids_use_by_unit_endpoint_per_unit(self):
        payloads = {
            "071400000000": _by_unit("071400000000", "MAZOWIECKIE", [{"year": "2023", "val": 155.0, "attrId": 1}]),
            "011200000000": _by_unit("011200000000", "MAŁOPOLSKIE", [{"year": "2023", "val": 225.9, "attrId": 1}]),
        }

        def fake_get(url, params=None, timeout=None):
            return _response(payloads[url.rsplit("/", 1)[1]])

        with mock.patch.object(server.requests, "get", side_effect=fake_get) as get:
            out = _call({
                "variable_id": "60559",
                "unit_ids": ["071400000000", "011200000000"],
                "year_from": 2022,
                "year_to": 2023,
            })

        self.assertEqual(get.call_count, 2)
        urls = [c.args[0] for c in get.call_args_list]
        self.assertEqual(urls, [
            f"{server.BDL_BASE}/data/by-unit/071400000000",
            f"{server.BDL_BASE}/data/by-unit/011200000000",
        ])
        for c in get.call_args_list:
            params = c.kwargs["params"]
            self.assertEqual(params["var-id"], "60559")
            self.assertEqual(params["year"], [2022, 2023])
            self.assertEqual(params["format"], "json")
            self.assertNotIn("unit-id", params)

        self.assertEqual(out["variableId"], 60559)
        self.assertEqual(out["measureUnitId"], 26)
        self.assertEqual(out["totalRecords"], 2)
        self.assertEqual([r["id"] for r in out["results"]], ["071400000000", "011200000000"])
        self.assertEqual(out["results"][1]["name"], "MAŁOPOLSKIE")
        self.assertEqual(out["results"][0]["values"][0]["val"], 155.0)
        self.assertNotIn("unitsWithoutData", out)
        self.assertNotIn("errors", out)

    def test_no_unit_ids_uses_by_variable_for_voivodeships(self):
        payload = {"totalRecords": 16, "variableId": 60559, "results": []}
        with mock.patch.object(server.requests, "get", return_value=_response(payload)) as get:
            out = _call({"variable_id": "60559", "year_to": 2023, "limit_units": 500})

        get.assert_called_once()
        self.assertEqual(get.call_args.args[0], f"{server.BDL_BASE}/data/by-variable/60559")
        params = get.call_args.kwargs["params"]
        self.assertEqual(params["unit-level"], 2)
        self.assertEqual(params["page-size"], 100)
        self.assertEqual(params["year"], 2023)
        self.assertNotIn("unit-id", params)
        self.assertEqual(out, payload)

    def test_duplicates_string_input_and_units_without_data(self):
        def fake_get(url, params=None, timeout=None):
            unit_id = url.rsplit("/", 1)[1]
            if unit_id == "999999999999":
                return _response(_by_unit(unit_id, "", None))
            return _response(_by_unit(unit_id, "Powiat m. st. Warszawa", [{"year": "2023", "val": 1.0, "attrId": 1}]))

        with mock.patch.object(server.requests, "get", side_effect=fake_get) as get:
            out = _call({"variable_id": "60559", "unit_ids": ["071412865000", "999999999999", "071412865000"]})
        self.assertEqual(get.call_count, 2)
        self.assertNotIn("year", get.call_args.kwargs["params"])
        self.assertEqual(out["totalRecords"], 1)
        self.assertEqual(out["unitsWithoutData"], ["999999999999"])

        with mock.patch.object(server.requests, "get", side_effect=fake_get) as get:
            out = _call({"variable_id": "60559", "unit_ids": "071412865000", "year_from": 2023})
        get.assert_called_once()
        self.assertEqual(get.call_args.args[0], f"{server.BDL_BASE}/data/by-unit/071412865000")
        self.assertEqual(get.call_args.kwargs["params"]["year"], [2023])
        self.assertEqual(out["totalRecords"], 1)

        with mock.patch.object(server.requests, "get", side_effect=fake_get):
            out = _call({"variable_id": "60559", "unit_ids": ["999999999999"]})
        self.assertEqual(out["variableId"], 60559)
        self.assertEqual(out["results"], [])
        self.assertEqual(out["unitsWithoutData"], ["999999999999"])

    def test_rate_limit_stops_and_reports_skipped_units(self):
        responses = [
            _response(_by_unit("A", "Unit A", [{"year": "2023", "val": 1.0, "attrId": 1}])),
            _response({}, status=429),
        ]
        with mock.patch.object(server.requests, "get", side_effect=responses) as get:
            out = _call({"variable_id": "60559", "unit_ids": ["A", "B", "C", "D"]})

        self.assertEqual(get.call_count, 2)
        self.assertEqual([r["id"] for r in out["results"]], ["A"])
        self.assertEqual(out["errors"][0]["unitId"], "B")
        self.assertEqual(out["errors"][1]["unitIds"], ["C", "D"])


if __name__ == "__main__":
    main()
