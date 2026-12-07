# Parking Intelligent

Application de bureau Tkinter pour le pointage d'un parking : aperçu de deux
caméras, détection de véhicules, lecture OCR des plaques et historique des
entrées/sorties conservé dans MySQL/MariaDB (XAMPP).

## Installation

Python 3.10 ou plus récent en 64 bits est nécessaire pour les dépendances
d'intelligence artificielle. Depuis le dossier du projet :

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

Le premier lancement peut nécessiter une connexion Internet pour télécharger
les poids YOLO et les modèles OCR EasyOCR. Les caméras 0 et 1 sont sélectionnées
par défaut ; leurs indices et la capacité du parking sont configurables dans
**Paramètres**.

Avant de lancer l'application, ouvrez le panneau XAMPP et démarrez **MySQL**.
Avec la configuration XAMPP habituelle, la connexion utilise `127.0.0.1:3306`,
l'utilisateur `root`, un mot de passe vide, et crée automatiquement la base
`parking_intelligent`. Le compte doit pouvoir créer la base et les tables, et
ajouter des index au schéma existant (`CREATE`, `ALTER`/`INDEX`). Apache n'est
utile que si vous voulez consulter phpMyAdmin.

Pour utiliser d'autres identifiants, définissez ces variables dans PowerShell
avant de lancer l'application :

```powershell
$env:PARKING_DB_HOST = "127.0.0.1"
$env:PARKING_DB_PORT = "3306"
$env:PARKING_DB_USER = "root"
$env:PARKING_DB_PASSWORD = "votre_mot_de_passe"
$env:PARKING_DB_NAME = "parking_intelligent"
```

Si le port MySQL de XAMPP a été modifié (par exemple `3307`), indiquez le port
réel avant de démarrer l'application :

```powershell
$env:PARKING_DB_PORT = "3307"
```

En cas d'échec, le message de démarrage affiche maintenant le détail retourné
par MySQL/MariaDB et précise si le problème concerne le serveur, les identifiants
ou les droits du compte. Le compte doit pouvoir créer la base et les tables.

Le schéma est aussi disponible dans [`database.sql`](./database.sql) : vous
pouvez l'importer dans phpMyAdmin, ou laisser l'application créer les tables.

Vérifiez que l'interpréteur est en 64 bits avec
`python -c "import struct; print(struct.calcsize('P') * 8)"` (le résultat doit
être `64`). L'interpréteur actuellement sélectionné dans cet environnement est
en 32 bits : créez l'environnement virtuel avec une installation Python 64 bits
avant d'installer les dépendances.

## Utilisation

1. Dans **Caméras**, démarrez le flux ou cliquez sur **Ouvrir une photo** pour tester sans caméra.
2. Cliquez sur **Capturer / lire**, vérifiez la plaque reconnue puis confirmez le pointage dans **Pointages**.
3. Vous pouvez aussi saisir une plaque et pointer directement une entrée ou une sortie.
4. Recherchez, filtrez, consultez ou supprimez un pointage depuis **Pointages**.
5. Exportez l'historique CSV depuis **Pointages** ou **Rapports**.

Les données sont enregistrées dans MySQL. Les entrées en double et les sorties
sans entrée active sont refusées. L'ancienne base SQLite `parking.db`, si elle
existe, n'est pas modifiée ni importée automatiquement.

## Conception de la base de données

L'application utilise la base MySQL `parking_intelligent` et crée les tables au
premier lancement. Les plaques sont enregistrées une seule fois dans `vehicles` ;
chaque passage fait référence au véhicule grâce à une clé étrangère.

| Table | Colonnes principales | Rôle |
|---|---|---|
| `vehicles` | `id` (clé primaire), `plate` (unique), `created_at` | Référentiel des véhicules |
| `parking_sessions` | `id` (clé primaire), `vehicle_id` (clé étrangère), `entered_at`, `exited_at` | Un enregistrement par visite ; `exited_at` reste vide tant que le véhicule est présent |
| `app_settings` | `key` (clé primaire), `value` | Capacité et indices des caméras |

Relations et règles :

- Un véhicule peut avoir plusieurs sessions au fil du temps.
- Chaque session appartient à un seul véhicule (`parking_sessions.vehicle_id` → `vehicles.id`).
- Un index unique sur `(vehicle_id, active_session_marker)` empêche qu'un véhicule ait deux sessions ouvertes ; le marqueur est `1` pendant la session et `NULL` après la sortie.
- Les index sur les entrées, sorties et véhicules accélèrent les recherches de sessions et le calcul de l'occupation.
- La capacité est vérifiée dans la transaction d'entrée en verrouillant le réglage correspondant ; deux entrées simultanées ne peuvent donc pas dépasser la capacité.
- Les dates sont conservées en `DATETIME` ; la durée est calculée à partir des heures d'entrée et de sortie.
- Au démarrage, l'application ajoute sans supprimer de données les index manquants dans une base existante et crée la capacité par défaut si elle n'est pas encore définie.
- Si vous avez des pointages dans l'ancienne base `parking.db`, gardez-en une copie : ils ne sont pas transférés automatiquement vers MySQL.

## Publication sur GitHub

Créez un dépôt vide sur GitHub, puis associez-le au dossier du projet :

```powershell
git init
git add main.py requirements.txt README.md database.sql .gitignore
git commit -m "Add smart parking application"
git branch -M main
git remote add origin https://github.com/VOTRE_COMPTE/VOTRE_DEPOT.git
git push -u origin main
```

Ne publiez pas de mot de passe MySQL ni les poids des modèles.

## Limites à connaître

La détection des véhicules utilise le modèle généraliste YOLOv8n. La localisation
de plaque repose sur des contours d'image et EasyOCR ; cette première version
n'est pas entraînée spécifiquement sur les plaques tunisiennes. La qualité de
lecture dépend de l'angle, de la lumière et de la résolution. Un déploiement
opérationnel nécessite de valider l'OCR sur des images tunisiennes et, si besoin,
d'entraîner un détecteur dédié aux plaques.
