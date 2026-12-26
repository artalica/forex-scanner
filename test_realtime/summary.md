## Test getRealTimeRates - ÉCHEC

Version du test : test_realtime 1.2 (2026-12-17)

### EURUSD

- ✅ **appel_api** : 8 bougies reçues
- ✅ **unite_timestamp** : millisecondes (premier timestamp brut : 1798156800000)
- ✅ **integrite** : pas de doublon, timestamps alignés sur l'heure, OHLC cohérent
- ✅ **bougie_en_cours** : aucune bougie non clôturée dans la réponse (heure en cours absente ou marché fermé)
- ❌ **trous** : 14 heure(s) de marché ouvert absente(s) : 12-25 08:00, 12-25 09:00, 12-25 10:00, 12-25 11:00, 12-25 12:00, 12-25 13:00, 12-25 14:00, 12-25 15:00 ... (UTC)
- ❌ **fraicheur** : dernière bougie clôturée attendue 12-25 21:00 UTC, trouvée 12-25 07:00 UTC (retard 14 h)
- ✅ **concordance_m1** : 8 heures identiques (veille)
- ⚠️ M1 du jour : réponse vide, comparaison avec les H1 du jour ignorée
- ⚠️ data/forex_candles.csv absent : comparaison avec les H4 du programme principal ignorée
