---
name: claim-read
version: 1.0
description: Ekstre ve talep bilgisini okuma ve kısa yanıt.
---

# claim-read

- Ekstre sorusunda `card.ekstre_getir` aracını çağır.
- Dönen `donem_borcu` ve `son_odeme` alanlarını aynen kullan.
- Kart/telefon gibi kişisel alanları cevaba taşıma.
- Kural sorularında `kb.search` kullan ve yalnız yürürlükteki belgeye dayan.
