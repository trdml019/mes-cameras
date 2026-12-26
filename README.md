# Mes caméras

Toutes vos caméras sur un seul écran, dans Home Assistant (téléphone, tablette, ordinateur).

## Installation

Il faut Home Assistant OS sur un Raspberry Pi 64 bits (ou un PC). La page « Applications » s'appelait « Modules complémentaires » dans les versions plus anciennes.

**Par GitHub (le plus simple)**

1. [Ajouter ce dépôt à Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Ftrdml019%2Fmes-cameras), ou collez `https://github.com/trdml019/mes-cameras` dans Paramètres > Applications > Boutique > ⋮ > Dépôts.
2. Ouvrez **Mes caméras** dans la boutique, puis Installer (quelques minutes), Démarrer, et activez **Afficher dans la barre latérale**.

**Par dossier partagé**

1. Installez l'application officielle **Samba share** dans Home Assistant et démarrez-la.
2. Depuis un ordinateur, ouvrez le partage **addons** et copiez-y le dossier **mes_cameras** (celui qui contient `config.yaml`).
3. Dans Home Assistant : Paramètres > Applications > Boutique > menu ⋮ > **Rechercher les mises à jour**.
4. Ouvrez **Mes caméras** sous « Applications locales », puis Installer (quelques minutes), Démarrer, et activez **Afficher dans la barre latérale**.

## Marques

| Marque | Connexion |
|---|---|
| Tapo (filaires) | Directe, avec le « compte caméra » créé dans l'appli Tapo |
| Ring | Compte Ring + code reçu |
| V380 Pro | Directe si le modèle accepte ONVIF/RTSP |
| 360Eyes Pro | Directe si l'option ONVIF existe dans l'appli |
| blurams | Par l'intégration non officielle [Ease Life Camera](https://github.com/asmsaifs/ease_life) |
| UBox | Par l'intégration non officielle [UBox Relay](https://github.com/plangenh/ubox-relay-bridge) (Home Assistant 2026.10+) |

Toute caméra déjà présente dans Home Assistant apparaît d'elle-même.

## Bon à savoir

- Ring et UBox ne jouent pas automatiquement, pour ménager les batteries. Cela se change dans Réglages.
- Les accès aux caméras restent sur l'appareil Home Assistant, dans les données du module. Ils se retrouvent aussi dans vos sauvegardes Home Assistant : protégez-les.
- L'écran n'est accessible qu'aux administrateurs de Home Assistant. Pour l'ouvrir à toute la famille, mettez `panel_admin: false` dans `config.yaml`. Attention : chacun pourra alors ajouter et retirer des caméras.
- Il n'y a pas d'enregistrement : l'application sert à regarder en direct.
- Moteur vidéo : [go2rtc](https://github.com/AlexxIT/go2rtc) (licence MIT).
