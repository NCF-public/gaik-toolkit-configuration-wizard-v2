"""Synthetic street-works notices for the Bedrock evaluation and the fine-tuning test.

    python make_dataset.py --count 240 --out street_works.jsonl

Each record is a short Finnish notice of a temporary traffic arrangement in an invented
municipality, written by a Claude model on Bedrock, with the fields a person would read
from it: work type (one of Digitraffic's ROAD_WORK classes), restriction, street, start and
end date. No real municipality, street address, person or permit is used: the model is told
to invent them, and the output is checked for the field set only.

The work types are spread evenly, so every class has examples; the model writes each notice
for a work type it is given, so the label is the one asked for, not one the model guessed.
"""

from __future__ import annotations

import argparse
import json
import random

import boto3

WORK_TYPES = [
    "BRIDGE",
    "BURIED_CABLES",
    "CRASH_BARRIER",
    "CULVERT_REPLACEMENT",
    "FINISHING_WORK",
    "JUNCTION",
    "LIGHTING",
    "MAINTENANCE",
    "MEASUREMENT",
    "OTHER",
    "PEDESTRIAN_AND_BICYCLE_PATH",
    "RESURFACING",
    "ROAD_CONSTRUCTION",
    "ROAD_SURFACE_MARKING",
    "BLASTING_WORK",
    "STRUCTURAL_IMPROVEMENT",
    "TREE_AND_VEGETATION_CUTTING",
]
RESTRICTIONS = ["ROAD_CLOSED", "LANE_CLOSED", "SPEED_LIMIT", "DETOUR", "NARROW_LANES", "NONE"]

PROMPT = """Kirjoita yksi lyhyt (3-6 lausetta) suomenkielinen kunnan tiedote tilapäisestä
liikennejärjestelystä. Keksi kunta, katu ja päivämäärät vuodelta 2027; älä käytä oikeita
kuntia, katuosoitteita, henkilöitä tai puhelinnumeroita. Työn laji: {work}. Rajoitus: {restr}.
Tyyli: {style}.

Vastaa vain JSONina:
{{"text": "tiedote", "street": "katu", "start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}}"""

STYLES = [
    "virallinen tiedote",
    "lyhyt verkkosivun uutinen",
    "urakoitsijan ilmoitus kunnalle",
    "asukkaille jaettava tiedote",
    "sähköposti kunnan liikennesuunnittelijalle",
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=240)
    ap.add_argument("--out", default="street_works.jsonl")
    ap.add_argument("--model", default="eu.anthropic.claude-sonnet-4-6")
    ap.add_argument("--region", default="eu-north-1")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rnd = random.Random(args.seed)
    client = boto3.client("bedrock-runtime", region_name=args.region)
    with open(args.out, "w", encoding="utf-8") as out:
        for i in range(args.count):
            work = WORK_TYPES[i % len(WORK_TYPES)]
            restr = rnd.choice(RESTRICTIONS)
            reply = client.converse(
                modelId=args.model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "text": PROMPT.format(
                                    work=work, restr=restr, style=rnd.choice(STYLES)
                                )
                            }
                        ],
                    }
                ],
                inferenceConfig={"maxTokens": 600, "temperature": 1.0},
            )
            text = reply["output"]["message"]["content"][0]["text"]
            try:
                item = json.loads(text[text.find("{") : text.rfind("}") + 1])
                assert {"text", "street", "start", "end"} <= set(item)
            except (ValueError, AssertionError):
                continue
            item.update(work_type=work, restriction=restr)
            out.write(json.dumps(item, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
