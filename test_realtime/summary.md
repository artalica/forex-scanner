## Test getRealTimeRates - ÉCHEC

Version du test : test_realtime 1.2 (2026-12-17)

### EURUSD

- ✅ **appel_api** : 44 bougies reçues
- ✅ **unite_timestamp** : millisecondes (premier timestamp brut : 1797379200000)
- ✅ **integrite** : pas de doublon, timestamps alignés sur l'heure, OHLC cohérent
- ✅ **bougie_en_cours** : aucune bougie non clôturée dans la réponse (heure en cours absente ou marché fermé)
- ❌ **trous** : 1 heure(s) de marché ouvert absente(s) : 12-17 20:00 (UTC)
- ❌ **fraicheur** : dernière bougie clôturée attendue 12-17 20:00 UTC, trouvée 12-17 19:00 UTC (retard 1 h)
- ❌ **concordance_m1** : 23/24 heures identiques (veille) ; écart max 0.90 pip à 12-16 23:00 ; seulement en temps réel : 0 ; seulement en M1 : 0
- ❌ **concordance_m1_jour** : 20/20 heures identiques (jour) ; écart max 0.00 pip ; seulement en temps réel : 0 ; seulement en M1 : 1
- ⚠️ data/forex_candles.csv absent : comparaison avec les H4 du programme principal ignorée
