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
