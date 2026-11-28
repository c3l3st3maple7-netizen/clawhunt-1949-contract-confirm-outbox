"""S2-CRM seam: member company lookup by unified social credit code.

The real lookup is a CRM call; this stub keeps the same contract: zero, one or many hits.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Company:
    id: str
    name: str
    uscc: str
    membership_state: str = "active"


class CompanyDirectory:
    def __init__(self, companies: list[Company] | None = None) -> None:
        self._by_uscc: dict[str, list[Company]] = {}
        for company in companies or []:
            self._by_uscc.setdefault(company.uscc, []).append(company)

    def find_by_uscc(self, uscc: str | None) -> list[Company]:
        if not uscc:
            return []
        return list(self._by_uscc.get(uscc.strip().upper(), []))

    @staticmethod
    def match_state(hits: list[Company]) -> str:
        """unique | none | multiple - what the reviewer sees and what the confirm step needs."""
        if len(hits) == 1:
            return "unique"
        if not hits:
            return "none"
        return "multiple"
