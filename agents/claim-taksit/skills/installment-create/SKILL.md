---
name: installment-create
description: Dönem borcunu kontrol edip taksitlendirme kaydı açma.
---

# installment-create

- Tutarı `period_debt` ile karşılaştır.
- `card.create_installment` yazma işlemidir; sistem bir kişinin onayını bekler. Sonuç onaydan
  sonra gelir.
- Reddedilirse sonuç gerekçeyi taşır: işlemin yapılmadığını söyle, tekrar çağırma.
