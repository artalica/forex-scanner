
name: Test indépendant - bougies H1 temps réel (dukascopy-node)

# Ce workflow est SÉPARÉ du workflow principal : il ne modifie ni fetch_forex.py,
# ni le dossier data/. Il écrit uniquement dans le dossier test_realtime/.
# Lancement manuel uniquement (aucune exécution automatique).
on:
  workflow_dispatch:
    inputs:
      instruments:
        description: "Instruments à tester, séparés par des virgules (ex. eurusd ou eurusd,usdjpy)"
        default: "eurusd"

permissions:
  contents: write

concurrency:
  group: forex-test-realtime
  cancel-in-progress: false

jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - name: Récupérer le dépôt
        uses: actions/checkout@v4

      - name: Installer Node.js
        uses: actions/setup-node@v4
        with:
          node-version: "20"

      - name: Installer dukascopy-node (version figée, sans toucher au dépôt)
        run: npm install --no-save --no-audit --no-fund dukascopy-node@1.52.0

      - name: Lancer le test
        env:
          INSTRUMENTS: ${{ github.event.inputs.instruments || 'eurusd' }}
          # Affiche dans le journal les adresses appelées et la provenance des données
          DEBUG: "dukascopy-node:urls,dukascopy-node:fetcher"
        run: node test_realtime.mjs

      # Compare heure par heure le cache du programme principal (données Dukascopy déjà téléchargées)
      # avec les mêmes mois récupérés chez dukascopy-node. Lecture seule.
      - name: Comparer avec le cache du programme principal
        if: always()
        env:
          INSTRUMENTS: ${{ github.event.inputs.instruments || 'eurusd' }}
        run: python3 compare_sources.py

      # Publication limitée au dossier test_realtime/ ; le reste du dépôt n'est jamais modifié.
      - name: Publier les résultats du test
        if: always()
        env:
          BRANCH: ${{ github.ref_name }}
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          mkdir -p test_realtime
          SAVE="$(mktemp -d)"
          cp -a test_realtime/. "$SAVE"/
          for i in 1 2 3 4 5; do
            git fetch origin "$BRANCH"
            git reset --hard "origin/$BRANCH"
            rm -rf test_realtime
            mkdir -p test_realtime
            cp -a "$SAVE"/. test_realtime/
            git add -A test_realtime
            if git diff --cached --quiet; then
              echo "Aucun changement à publier."
              exit 0
            fi
            git commit -m "Test temps réel du $(date -u +%Y-%m-%d_%H%M)"
            if git push origin "HEAD:$BRANCH"; then
              echo "Publication réussie (tentative $i)."
              exit 0
            fi
            echo "::warning::Publication refusée (tentative $i/5), nouvelle tentative..."
            sleep $((i * 5))
          done
          echo "::error::Publication impossible après 5 tentatives."
          exit 1
