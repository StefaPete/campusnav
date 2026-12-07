# QA report - campusnav build

Result: **PASS**

## Failures

- none

## Connectivity (standard profile)

- Numbered rooms: 183; connected: 183.
- Unnamed spaces: L2-nan (connected), L3-nan (connected).

## Step-free (no stairs) reachability from the L1 lift room P1-02

| Level | Reachable | Numbered rooms |
|---|---|---|
| L1 | 95 | 95 |
| L2 | 80 | 80 |
| L3 | 0 | 8 |

Expected: all of L1 and L2, none of L3 (lift P1-02 serves L1-L2 only).

## Connector attachments

| Connector | Level | Room | Name | Attached by | Distance to room (m) |
|---|---|---|---|---|---|
| lift | L1 | L1-P1-02 | LIFT | room_id in edits.gpkg | 0.00 |
| stair_west | L1 | L1-P1-81 | STAIR | room_id in edits.gpkg | 0.00 |
| stair_east | L1 | L1-P1-80 | STAIR | room_id in edits.gpkg | 0.00 |
| stair_central | L2 | L2-P2-45 | STAIR | room_id in edits.gpkg | 0.00 |
| stair_central | L3 | L3-P3-01 | STAIR | room_id in edits.gpkg | 0.00 |
| lift | L2 | L2-P2-59 | PLANETARIUM FOYER | room_id in edits.gpkg | 0.00 |
| stair_west | L2 | L2-P2-59 | PLANETARIUM FOYER | room_id in edits.gpkg | 0.00 |
| stair_east | L2 | L2-P2-63 | CORRIDOR | room_id in edits.gpkg | 0.00 |

## Graph

- Nodes: 1039; edges: 3036 (lift 1, stair_central 1, stair_east 1, stair_west 1, walk 3032).
- doors_review rows used: 215; rejected: 1; connectors used: 8.

| Level | door | entrance | opening |
|---|---|---|---|
| L1 | 95 | 5 | 15 |
| L2 | 87 | 0 | 4 |
| L3 | 8 | 0 | 1 |

## Known exceptions (not failures)

- rooms has 185 polygons = 183 numbered rooms + 2 unnamed spaces (L2, L3); room_labels has 184 points = the 183 numbered rooms + P3-E02 Observation Platform, which has no boundary and is not routable.
- P2-34 is two polygons (L2-P2-34_1 STAFF ROOM, L2-P2-34_2 KITCHENETTE); rooms are keyed by room_id.
- Door and connector topology comes from an automated demo review, not a survey.

## P re-anchor (gis/p_anchor.json, scripts/fit_plan.py)

- Anchor: applied.
- Reference: way/80334987 ((c) OpenStreetMap contributors, ODbL 1.0), 2398.4 m²; pilot L1 outline 2485.1 m².
- Transform (EPSG:7854, scale 1): rotation +0.519 deg about (282176.862, 6145592.825), then dx -1.234 / dy -1.543 m (shift 1.976 m).
- Limits: median <= 0.5 m, RMS <= 1.0 m, IoU >= 0.95; max and Hausdorff reported only.

| L1 outline vs footprint | median m | RMS m | max m | Hausdorff m | IoU | centroid dx / dy m |
|---|---|---|---|---|---|---|
| raw | 1.452 | 1.451 | 2.624 | 2.737 | 0.8849 | -1.175 / -1.522 |
| as built | 0.41 | 0.626 | 1.736 | 1.815 | 0.9543 | 0.059 / 0.021 |

