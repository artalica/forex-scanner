## Test getRealTimeRates - ÉCHEC

Version du test : test_realtime 1.1 (2026-12-17)

### EURUSD

- ✅ **appel_api** : 40 bougies reçues
- ✅ **unite_timestamp** : millisecondes (premier timestamp brut : 1797379200000)
- ✅ **integrite** : pas de doublon, timestamps alignés sur l'heure, OHLC cohérent
- ✅ **bougie_en_cours** : aucune bougie non clôturée dans la réponse (heure en cours absente ou marché fermé)
- ✅ **trous** : aucune heure manquante entre 12-16 00:00 et 12-17 15:00 UTC
- ✅ **fraicheur** : dernière bougie clôturée = 12-17 15:00 UTC, exactement l'attendue
- ❌ **concordance_m1** : 23/24 heures identiques (veille) ; écart max 0.90 pip à 12-16 23:00 ; seulement en temps réel : 0 ; seulement en M1 : 0
- ✅ **concordance_m1_jour** : 16 heures identiques (jour)
- ⚠️ data/forex_candles.csv absent : comparaison avec les H4 du programme principal ignorée
