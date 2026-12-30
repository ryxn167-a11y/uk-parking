#!/usr/bin/env python3
"""
Unit & integration tests for scripts/sync-dtro.py.
Covers OSGB36->WGS84 accuracy, DfT D-TRO v4.0.0/v5.0.0 fixtures, filtering, tiling,
and schedule compatibility with src/rules/timeParser.ts.
"""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "sync-dtro.py"

spec = importlib.util.spec_from_file_location("sync_dtro", SCRIPT_PATH)
assert spec and spec.loader
sync_dtro = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_dtro)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, h)))


class TestSyncDtro(unittest.TestCase):
    def test_osgb36_to_wgs84_accuracy(self) -> None:
        # Taunton East Reach (from official DfT v5.0.0 SYL example)
        lat_t, lon_t = sync_dtro.osgb36_to_wgs84(323158.0, 124529.0)
        self.assertLess(haversine_m(lat_t, lon_t, 51.0159, -3.0972), 150.0)
        self.assertAlmostEqual(lat_t, 51.015, delta=0.003)
        self.assertAlmostEqual(lon_t, -3.097, delta=0.003)

        # 10 Downing Street / SW1A 2AA (verified via OS / postcodes.io: 530047, 179951 -> 51.503541, -0.12767)
        lat_l, lon_l = sync_dtro.osgb36_to_wgs84(530047.0, 179951.0)
        self.assertLess(haversine_m(lat_l, lon_l, 51.503541, -0.12767), 5.0)

    def test_wkt_linestring_polygon_point_and_z(self) -> None:
        line = sync_dtro.parse_wkt_to_geojson("SRID=27700;LINESTRING(323158 124529, 323252 124546)")
        self.assertIsNotNone(line)
        self.assertEqual(line["type"], "LineString")
        self.assertEqual(len(line["coordinates"]), 2)

        poly = sync_dtro.parse_wkt_to_geojson(
            "SRID=4326;POLYGON((-0.295 51.500, -0.290 51.500, -0.290 51.505, -0.295 51.505, -0.295 51.500))"
        )
        self.assertIsNotNone(poly)
        self.assertEqual(poly["type"], "Polygon")

        pt = sync_dtro.parse_wkt_to_geojson("SRID=27700;POINT Z (530034 180381 12.5)")
        self.assertIsNotNone(pt)
        self.assertEqual(pt["type"], "Point")

    def test_v5_syl_no_waiting(self) -> None:
        rec = {
            "schemaVersion": "5.0.0",
            "data": {
                "source": {
                    "actionType": "new",
                    "currentTraOwner": 9001,
                    "troName": "Somerset SYL Order",
                    "reference": "syl-1",
                    "provision": [
                        {
                            "actionType": "new",
                            "orderReportingPoint": "permanentNoticeOfMaking",
                            "provisionDescription": "No waiting - single yellow line - Mon-Sun 9am-8pm",
                            "reference": "prov-syl-1",
                            "regulatedPlace": [
                                {
                                    "description": "East Reach, Taunton, northside",
                                    "type": "regulationLocation",
                                    "directedLinear": {
                                        "directedLineString": "SRID=27700;LINESTRING(323158 124529,323252 124546)"
                                    },
                                }
                            ],
                            "regulation": {
                                "regulationType": "kerbsideNoWaiting",
                                "timeZone": "Europe/London",
                                "condition": {
                                    "negate": False,
                                    "timeValidity": {
                                        "start": "2024-12-10T09:00:00",
                                        "isPlaceholderTro": False,
                                        "validPeriod": [
                                            {
                                                "recurringDayWeekMonthPeriod": [
                                                    {
                                                        "applicableDay": [
                                                            "friday",
                                                            "monday",
                                                            "saturday",
                                                            "sunday",
                                                            "thursday",
                                                            "tuesday",
                                                            "wednesday",
                                                        ]
                                                    }
                                                ],
                                                "recurringTimePeriodOfDay": [
                                                    {
                                                        "startTimeOfPeriod": "09:00:00",
                                                        "endTimeOfPeriod": "20:00:00",
                                                    }
                                                ],
                                            }
                                        ],
                                    },
                                },
                            },
                        }
                    ],
                }
            },
        }
        spots, zones = sync_dtro.parse_dtro_record(rec, date(2026, 12, 29))
        self.assertEqual(len(spots), 1)
        self.assertEqual(len(zones), 0)
        s = spots[0]
        self.assertEqual(s["source"], "dft-dtro")
        self.assertEqual(s["name"], "East Reach")
        self.assertEqual(s["restrictionRaw"], "No Waiting (D-TRO)")
        self.assertEqual(s["timesOfOperation"], "Daily 09:00-20:00")
        self.assertEqual(s["lineGeometry"]["type"], "LineString")

    def test_v5_paid_rates_and_limited_waiting(self) -> None:
        paid_rec = {
            "schemaVersion": "5.0.0",
            "data": {
                "source": {
                    "actionType": "new",
                    "troName": "Taunton Paid Order",
                    "reference": "paid-1",
                    "provision": [
                        {
                            "actionType": "new",
                            "orderReportingPoint": "permanentNoticeOfMaking",
                            "provisionDescription": "Paid parking bay",
                            "reference": "prov-paid-1",
                            "regulatedPlace": [
                                {
                                    "description": "High Street, Taunton, west side",
                                    "type": "regulationLocation",
                                    "linearGeometry": {
                                        "linestring": "SRID=27700;LINESTRING(322700 124500,322750 124510)"
                                    },
                                }
                            ],
                            "regulation": {
                                "regulationType": "kerbsidePaymentParkingPlace",
                                "conditionSet": {
                                    "operator": "and",
                                    "conditions": [
                                        {
                                            "negate": False,
                                            "timeValidity": {
                                                "start": "2024-09-22T08:00:00",
                                                "validPeriod": [
                                                    {
                                                        "recurringDayWeekMonthPeriod": [
                                                            {
                                                                "applicableDay": [
                                                                    "monday",
                                                                    "tuesday",
                                                                    "wednesday",
                                                                    "thursday",
                                                                    "friday",
                                                                    "saturday",
                                                                ]
                                                            }
                                                        ],
                                                        "recurringTimePeriodOfDay": [
                                                            {
                                                                "startTimeOfPeriod": "07:00:00",
                                                                "endTimeOfPeriod": "18:00:00",
                                                            }
                                                        ],
                                                    }
                                                ],
                                            },
                                            "rateTable": {
                                                "rateLineCollection": [
                                                    {
                                                        "applicableCurrency": "GBP",
                                                        "maxValueCollection": 17,
                                                        "rateLine": [
                                                            {"durationEnd": "00:59:59", "value": 3.2},
                                                            {"durationEnd": "01:59:59", "value": 4.2},
                                                        ],
                                                    }
                                                ]
                                            },
                                        }
                                    ],
                                },
                            },
                        },
                        {
                            "actionType": "new",
                            "orderReportingPoint": "permanentNoticeOfMaking",
                            "provisionDescription": "Limited waiting 2 hours",
                            "reference": "prov-lim-1",
                            "regulatedPlace": [
                                {
                                    "description": "North Street, Taunton",
                                    "type": "regulationLocation",
                                    "linearGeometry": {
                                        "linestring": "SRID=27700;LINESTRING(322650 124560,322690 124580)"
                                    },
                                }
                            ],
                            "regulation": {
                                "regulationType": "kerbsideLimitedWaiting",
                                "condition": {
                                    "negate": False,
                                    "timeValidity": {
                                        "start": "2024-01-01T00:00:00",
                                        "validPeriod": [
                                            {
                                                "recurringDayWeekMonthPeriod": [
                                                    {"applicableDay": ["monday", "tuesday", "wednesday", "thursday", "friday"]}
                                                ],
                                                "recurringTimePeriodOfDay": [
                                                    {"startTimeOfPeriod": "08:00:00", "endTimeOfPeriod": "18:00:00"}
                                                ],
                                                "maxStayNoReturn": {"maxStay": "PT2H", "noReturn": "PT1H"},
                                            }
                                        ],
                                    },
                                },
                            },
                        },
                    ],
                }
            },
        }
        spots, _ = sync_dtro.parse_dtro_record(paid_rec, date(2026, 12, 29))
        self.assertEqual(len(spots), 2)
        paid = spots[0]
        self.assertEqual(paid["restrictionRaw"], "Paid-for Parking")
        self.assertEqual(paid["timesOfOperation"], "Mon-Sat 07:00-18:00")
        self.assertEqual(paid["tariff"], "£3.20 (1h), £4.20 (2h), max £17.00")

        lim = spots[1]
        self.assertEqual(lim["restrictionRaw"], "Limited Waiting")
        self.assertEqual(lim["timesOfOperation"], "Mon-Fri 08:00-18:00")
        self.assertEqual(lim["maximumStay"], "2 hours (no return 1 hour)")

    def test_v4_stockport_ev_and_permit_and_cpz(self) -> None:
        ev_rec = {
            "schemaVersion": "4.0.0",
            "data": {
                "source": {
                    "actionType": "new",
                    "currentTraOwner": 4235,
                    "troName": "Stockport (Edward Street) Order 2013",
                    "reference": "2449-S",
                    "provision": [
                        {
                            "actionType": "new",
                            "orderReportingPoint": "permanentNoticeOfMaking",
                            "provisionDescription": "No Stopping Except Electric Vehicles",
                            "reference": "2449-S(1)",
                            "regulatedPlace": [
                                {
                                    "description": "Edward Street, Stockport Central",
                                    "type": "regulationLocation",
                                    "linearGeometry": {
                                        "linestring": "SRID=27700;LINESTRING(389678.3 389928.5,389667.7 389922.4)"
                                    },
                                }
                            ],
                            "regulation": {
                                "generalRegulation": {"regulationType": "kerbsideNoStopping"},
                                "conditionSet": {
                                    "operator": "and",
                                    "conditions": [
                                        {"negate": False, "timeValidity": {"start": "2013-07-11T00:00:00"}},
                                        {"negate": True, "vehicleCharacteristics": {"fuelType": ["electric"]}},
                                    ],
                                },
                            },
                        },
                        {
                            "actionType": "new",
                            "orderReportingPoint": "permanentNoticeOfMaking",
                            "provisionDescription": "Permit holders only Mon-Fri 8am-5pm",
                            "reference": "permit-baronsmede",
                            "regulatedPlace": [
                                {
                                    "description": "Baronsmede, Ealing W5",
                                    "type": "regulationLocation",
                                    "linearGeometry": {
                                        "linestring": "SRID=4326;LINESTRING(-0.2932 51.5016,-0.2890 51.5030)"
                                    },
                                }
                            ],
                            "regulation": {
                                "regulationType": "kerbsidePermitParkingPlace",
                                "condition": {
                                    "negate": False,
                                    "timeValidity": {
                                        "start": "2026-01-01T00:00:00",
                                        "validPeriod": [
                                            {
                                                "recurringDayWeekMonthPeriod": [
                                                    {"applicableDay": ["monday", "tuesday", "wednesday", "thursday", "friday"]}
                                                ],
                                                "recurringTimePeriodOfDay": [
                                                    {"startTimeOfPeriod": "08:00:00", "endTimeOfPeriod": "17:00:00"}
                                                ],
                                            }
                                        ],
                                    },
                                },
                            },
                        },
                        {
                            "actionType": "new",
                            "orderReportingPoint": "permanentNoticeOfMaking",
                            "provisionDescription": "Controlled Parking Zone GP",
                            "reference": "cpz-gp",
                            "regulatedPlace": [
                                {
                                    "description": "Zone GP, Ealing",
                                    "type": "regulationLocation",
                                    "polygon": {
                                        "polygon": "SRID=4326;POLYGON((-0.295 51.500,-0.288 51.500,-0.288 51.505,-0.295 51.505,-0.295 51.500))"
                                    },
                                }
                            ],
                            "regulation": {
                                "regulationType": "kerbsideControlledParkingZone",
                                "condition": {"negate": False, "timeValidity": {"start": "2024-01-01T00:00:00"}},
                            },
                        },
                    ],
                }
            },
        }
        spots, zones = sync_dtro.parse_dtro_record(ev_rec, date(2026, 12, 29))
        self.assertEqual(len(spots), 2)
        self.assertEqual(spots[0]["category"], "ev")
        self.assertEqual(spots[0]["restrictionRaw"], "EV Charging Only")
        self.assertEqual(spots[0]["timesOfOperation"], "At Any Time")

        self.assertEqual(spots[1]["name"], "Baronsmede")
        self.assertEqual(spots[1]["restrictionRaw"], "Permit Holders Only")
        self.assertEqual(spots[1]["timesOfOperation"], "Mon-Fri 08:00-17:00")

        self.assertEqual(len(zones), 1)
        self.assertEqual(zones[0]["code"], "CPZ")

    def test_filters_revoked_proposals_and_expired_ttros(self) -> None:
        records = [
            {
                "data": {
                    "source": {
                        "actionType": "fullRevoke",
                        "provision": [
                            {
                                "actionType": "new",
                                "orderReportingPoint": "permanentNoticeOfMaking",
                                "regulatedPlace": [{"pointGeometry": {"point": "SRID=4326;POINT(-0.29 51.50)"}}],
                                "regulation": {"regulationType": "kerbsideNoWaiting"},
                            }
                        ],
                    }
                }
            },
            {
                "data": {
                    "source": {
                        "actionType": "new",
                        "provision": [
                            {
                                "actionType": "new",
                                "orderReportingPoint": "permanentNoticeOfProposal",
                                "regulatedPlace": [{"pointGeometry": {"point": "SRID=4326;POINT(-0.29 51.50)"}}],
                                "regulation": {"regulationType": "kerbsideNoWaiting"},
                            },
                            {
                                "actionType": "new",
                                "orderReportingPoint": "permanentNoticeOfMaking",
                                "regulatedPlace": [{"pointGeometry": {"point": "SRID=4326;POINT(-0.29 51.50)"}}],
                                "regulation": {
                                    "regulationType": "kerbsideNoWaiting",
                                    "condition": {
                                        "negate": False,
                                        "timeValidity": {"start": "2024-01-01T00:00:00", "end": "2025-12-31T23:59:59"},
                                    },
                                },
                            },
                            {
                                "actionType": "revoke",
                                "orderReportingPoint": "permanentNoticeOfMaking",
                                "regulatedPlace": [{"pointGeometry": {"point": "SRID=4326;POINT(-0.29 51.50)"}}],
                                "regulation": {"regulationType": "kerbsidePermitParkingPlace"},
                            },
                        ],
                    }
                }
            },
        ]
        for rec in records:
            spots, zones = sync_dtro.parse_dtro_record(rec, date(2026, 12, 29))
            self.assertEqual(spots, [])
            self.assertEqual(zones, [])

    def test_end_to_end_cli_and_ts_schedule_validation(self) -> None:
        fixture = [
            {
                "schemaVersion": "5.0.0",
                "data": {
                    "source": {
                        "actionType": "new",
                        "troName": "CLI Test Order",
                        "reference": "cli-1",
                        "provision": [
                            {
                                "actionType": "new",
                                "orderReportingPoint": "permanentNoticeOfMaking",
                                "provisionDescription": "Permit Holders Only",
                                "reference": "cli-p1",
                                "regulatedPlace": [
                                    {
                                        "description": "Baronsmede, Ealing",
                                        "type": "regulationLocation",
                                        "linearGeometry": {
                                            "linestring": "SRID=4326;LINESTRING(-0.2932 51.5016,-0.2890 51.5030)"
                                        },
                                    }
                                ],
                                "regulation": {
                                    "regulationType": "kerbsidePermitParkingPlace",
                                    "condition": {
                                        "negate": False,
                                        "timeValidity": {
                                            "start": "2026-01-01T00:00:00",
                                            "validPeriod": [
                                                {
                                                    "recurringDayWeekMonthPeriod": [
                                                        {"applicableDay": ["monday", "tuesday", "wednesday", "thursday", "friday"]}
                                                    ],
                                                    "recurringTimePeriodOfDay": [
                                                        {"startTimeOfPeriod": "08:00:00", "endTimeOfPeriod": "17:00:00"}
                                                    ],
                                                }
                                            ],
                                        },
                                    },
                                },
                            },
                            {
                                "actionType": "new",
                                "orderReportingPoint": "permanentNoticeOfMaking",
                                "provisionDescription": "No waiting at any time",
                                "reference": "cli-p2",
                                "regulatedPlace": [
                                    {
                                        "description": "East Reach, Taunton",
                                        "type": "regulationLocation",
                                        "directedLinear": {
                                            "directedLineString": "SRID=27700;LINESTRING(323158 124529,323252 124546)"
                                        },
                                    }
                                ],
                                "regulation": {"regulationType": "kerbsideNoWaiting"},
                            },
                        ],
                    }
                },
            }
        ]

        with tempfile.TemporaryDirectory() as td:
            in_file = Path(td) / "fixtures.json"
            out_dir = Path(td) / "out"
            in_file.write_text(json.dumps(fixture), encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--input", str(in_file), "--output-dir", str(out_dir), "--as-of", "2026-12-29"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("2 kerbside spots", proc.stdout)

            manifest = json.loads((out_dir / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["source"], "dft-dtro")
            self.assertEqual(manifest["totalSpots"], 2)
            self.assertEqual(len(manifest["areas"]), 1)
            tile_file = out_dir / "dtro-1.json"
            self.assertTrue(tile_file.exists())

            # Validate every generated timesOfOperation parses cleanly with src/rules/timeParser.ts
            node_check = (
                "import fs from 'node:fs';"
                "import { parseTimesOfOperation } from './src/rules/timeParser.ts';"
                f"const d = JSON.parse(fs.readFileSync({json.dumps(str(tile_file))}, 'utf8'));"
                "for (const s of d.spots) {"
                "  const w = parseTimesOfOperation(s.timesOfOperation);"
                "  if (w.length === 0) { console.error('Unparsed:', s); process.exit(1); }"
                "}"
                "console.log('Validated', d.spots.length, 'D-TRO schedules');"
            )
            node_proc = subprocess.run(
                ["node", "--experimental-strip-types", "-e", node_check],
                cwd=str(ROOT),
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("Validated 2 D-TRO schedules", node_proc.stdout)

    def test_production_csv_v35_list_schema(self) -> None:
        v35_payload = {
            "source": {
                "actionType": "new",
                "troName": "Kent County Council Dover Order",
                "reference": "kent-1",
                "provision": [
                    {
                        "actionType": "new",
                        "orderReportingPoint": "permanentNoticeOfMaking",
                        "provisionDescription": "Limited waiting Mon-Sat 8am-6pm 2 hours, no return within 1 hour",
                        "reference": "kent-p1",
                        "regulatedPlace": [
                            {
                                "description": "High Street, Dover",
                                "linearGeometry": {
                                    "linestring": "SRID=27700;LINESTRING(631800 141400,631840 141420)"
                                },
                            }
                        ],
                        "regulation": [
                            {
                                "generalRegulation": {"regulationType": "kerbsideLimitedWaiting"},
                                "conditionSet": [
                                    {
                                        "operator": "and",
                                        "conditions": [
                                            {
                                                "negate": False,
                                                "timeValidity": {
                                                    "start": "2024-01-01T00:00:00",
                                                    "validPeriod": [
                                                        {
                                                            "recurringDayWeekMonthPeriod": [
                                                                {"applicableDay": ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday"]}
                                                            ],
                                                            "recurringTimePeriodOfDay": [
                                                                {"startTimeOfPeriod": "08:00:00", "endTimeOfPeriod": "18:00:00"}
                                                            ],
                                                        }
                                                    ],
                                                },
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        }
        import csv as csv_mod

        with tempfile.TemporaryDirectory() as td:
            csv_path = Path(td) / "dtros_prod.csv"
            with open(csv_path, "w", encoding="utf-8-sig", newline="") as fh:
                w = csv_mod.writer(fh)
                w.writerow(["Id", "SchemaVersion", "Created", "LastUpdated", "Data"])
                w.writerow(["id-1", "3.5.0", "01/01/2026", "01/01/2026", json.dumps(v35_payload)])

            recs = list(sync_dtro.iter_records_from_path(csv_path))
            self.assertEqual(len(recs), 1)
            spots, _ = sync_dtro.parse_dtro_record(recs[0], date(2026, 12, 30))
            self.assertEqual(len(spots), 1)
            self.assertEqual(spots[0]["timesOfOperation"], "Mon-Sat 08:00-18:00")
            self.assertEqual(spots[0]["maximumStay"], "2 hours (no return 1 hour)")

    def test_no_waiting_at_any_time_with_timed_loading_window(self) -> None:
        rec = {
            "schemaVersion": "3.5.1",
            "data": {
                "source": {
                    "actionType": "new",
                    "troName": "Nottingham City Council Order",
                    "reference": "nott-1",
                    "provision": [
                        {
                            "actionType": "new",
                            "orderReportingPoint": "permanentNoticeOfMaking",
                            "provisionDescription": "No Waiting At Any Time/No Loading Mon-Fri 7.30am-9.30am and 4pm-6pm",
                            "reference": "nott-p1",
                            "regulatedPlace": [
                                {
                                    "description": "BURTON STREET - side of road: north",
                                    "linearGeometry": {
                                        "linestring": "SRID=4326;LINESTRING(-1.151 52.956,-1.149 52.956)"
                                    },
                                }
                            ],
                            "regulation": {
                                "generalRegulation": {"regulationType": "kerbsideNoWaiting"},
                                "condition": {
                                    "negate": False,
                                    "timeValidity": {
                                        "start": "2024-01-01T00:00:00",
                                        "validPeriod": [
                                            {
                                                "recurringDayWeekMonthPeriod": [
                                                    {"applicableDay": ["monday", "tuesday", "wednesday", "thursday", "friday"]}
                                                ],
                                                "recurringTimePeriodOfDay": [
                                                    {"startTimeOfPeriod": "07:30:00", "endTimeOfPeriod": "09:30:00"},
                                                    {"startTimeOfPeriod": "16:00:00", "endTimeOfPeriod": "18:00:00"},
                                                ],
                                            }
                                        ],
                                    },
                                },
                            },
                        }
                    ],
                }
            },
        }
        spots, _ = sync_dtro.parse_dtro_record(rec, date(2026, 12, 30))
        self.assertEqual(len(spots), 1)
        self.assertEqual(spots[0]["timesOfOperation"], "At Any Time")


if __name__ == "__main__":
    unittest.main()
