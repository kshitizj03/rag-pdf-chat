"""Local and Cloudflare vectors must match, or benchmark numbers mean nothing."""

import math
import os

import pytest

PASSAGES = [
    "Net sales increased 6% during 2023 compared to 2022, driven primarily by higher services.",
    "Purchases of property, plant and equipment (PP&E) (1,577) (1,373) (1,420)",
    "Total current assets 143,566 135,405",
    "The Company is exposed to the risk of loss from changes in foreign currency exchange rates.",
    "Research and development 29,915 26,251 21,914",
    "Item 1A. Risk Factors",
    "Our business depends on our ability to attract and retain highly skilled employees.",
    "Cash and cash equivalents $ 29,965 $ 23,646",
    "Gross margin percentage: Products 36.5% 36.3% 35.3%",
    "We repurchased 471 million shares of common stock for $77.6 billion.",
    "Basic earnings per share $ 6.16 $ 6.15 $ 5.67",
    "The effective tax rate was lower than the statutory federal rate due to foreign earnings.",
    "Long-term debt 95,281 98,959",
    "Legal proceedings are subject to inherent uncertainties and unfavorable rulings could occur.",
    "See accompanying Notes to Consolidated Financial Statements.",
    "Revenue from cloud services is recognized ratably over the contract term.",
    "Inventories 6,331 4,946",
    "Management assessed the effectiveness of internal control over financial reporting.",
    "Depreciation and amortization 11,519 11,104 11,284",
    "Supply chain disruptions could materially adversely affect our results of operations.",
]


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True)) / (math.hypot(*a) * math.hypot(*b))


@pytest.mark.live
@pytest.mark.skipif(
    not (os.environ.get("CLOUDFLARE_ACCOUNT_ID") and os.environ.get("CLOUDFLARE_API_TOKEN")),
    reason="needs CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN",
)
async def test_local_and_hosted_match():
    from app.config import Settings
    from app.embed import embed

    local = await embed(PASSAGES, Settings(database_url="unused", embed_backend="local"))
    hosted = await embed(PASSAGES, Settings(database_url="unused", embed_backend="cloudflare"))

    assert min(cosine(a, b) for a, b in zip(local, hosted, strict=True)) >= 0.99
