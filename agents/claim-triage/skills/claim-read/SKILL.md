---
name: claim-read
description: Ekstre ve kural bilgisini okuyup kısa yanıt verme.
---

# claim-read

- Ekstre sorusunda `card.get_statement` aracını çağır.
- `period_debt`, `minimum_payment` ve `due_date` alanlarını aynen kullan.
- Kart, telefon ve kimlik bilgisini cevaba taşıma.
- Kural sorusunda `kb.search` kullan ve yalnız yürürlükteki belgeye dayan (bkz. rules-2026.md).
