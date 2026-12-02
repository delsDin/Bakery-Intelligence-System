# Module `catalog` : Catalogue Produits et Médias WebP

## 1. Besoin métier et périmètre
* **Type** : Obligatoire (`required=True`).
* **Objectif** : Exposer le catalogue public (catégories, produits, options de personnalisation) et gérer le stockage optimisé des photos en WebP.
* **Dépendances** : `core_auth`.

## 2. Règles métier
* Validation stricte des images uploadées (MIME, taille max 5 Mo, décodage réel Pillow, correction EXIF, redimensionnement max 1600 px, compression WebP) et nettoyage de l'ancienne photo produit.
* Validation anti XSS des URL d'images (`validate_safe_image_url`).
* En-tête HTTP `Cache-Control: public, max-age=31536000, immutable` sur `/media/*`.
* Téléversement de preuve livraison dédié aux livreurs (`POST /api/media/delivery-proof`) sans accès à l'upload catalogue.

## 3. Modèles, endpoints et permissions
* **Modèles** : `Category`, `Product`, `ProductOption`.
* **Endpoints** : `/api/categories/*`, `/api/products/*`, `/api/media/*`.
* **Permissions** : `catalog:manage`, `catalog:media:upload`, `catalog:media:delete`, `catalog:media:delivery_proof`.
* **Tests associés** : `tests/test_media.py`, `tests/test_production_hardening.py`.
