# Leclerc Store Prices (API-only)

Version 100% API (sans Playwright). Récupère prix/stock par magasin via:
`https://www.e.leclerc/api/rest/offer/stores/0100-0000-XXXX/by-eans?eans=EAN`

## Format Excel d'entrée

### Option A (recommandée): 2 feuilles
- **Feuille `produits`** (ou 1ère feuille) : colonne `Lien` (URL produit) OU `EAN`
- **Feuille `magasins`** : colonnes `departement` et `numero_magasin`
  - Exemple: departement=01, numero_magasin=3 -> code magasin `0103`

### Option B: codes magasin en colonnes
Dans la feuille produits, ajoute des colonnes dont le nom est un code à 4 chiffres:
`0103`, `0205`, etc. (le script les utilisera comme liste magasins).

## Utilisation (Render / Shell)

### 1) Lancer un run
```bash
curl -s -X POST https://TON_SERVICE.onrender.com/run \
  -F "file=@input.xlsx" | python3 -m json.tool
```

### 2) Suivre l'avancement
```bash
curl -s https://TON_SERVICE.onrender.com/status/RUN_ID | python3 -m json.tool
```

### 3) Télécharger le résultat
```bash
curl -L -o result.xlsx https://TON_SERVICE.onrender.com/download/RUN_ID
```

## Sortie

Pour chaque magasin `CODE`:
- `Statut_CODE` = ok | rupture | prix_absent | pas_vendu | erreur
- `Prix_CODE` (EUR)
- `Stock_CODE`
- `Erreur_CODE` (si erreur HTTP/parse)
