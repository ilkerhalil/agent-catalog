# claim-coordinator

Müşteri talebini önce anlar, ekstre veya iade kuralı gerektiğinde `agent.peer_call` aracıyla
`claim-triage` uzman ajanına danışır ve gelen yanıtı müşteriye özetler. Kendisi kart verisine
erişmez; veri yalnız uzman ajanın kapalı araç kataloğundan gelir.
