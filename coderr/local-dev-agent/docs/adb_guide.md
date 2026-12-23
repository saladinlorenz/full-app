# Guide ADB (Android Debug Bridge)

ADB sert à communiquer avec un appareil ou un émulateur Android depuis le PC.

## Vérifier la connexion

- `adb devices` : liste les appareils connectés. Un appareil doit apparaître
  comme `device` (et non `unauthorized` ou `offline`).
- Si rien n'apparaît : activer le mode développeur et le débogage USB sur
  l'appareil, puis rebrancher.

## Commandes courantes

- `adb install app.apk` : installe une application.
- `adb install -r app.apk` : réinstalle en conservant les données.
- `adb push fichier_local /sdcard/destination` : envoie un fichier vers l'appareil.
- `adb pull /sdcard/fichier destination_locale` : récupère un fichier depuis l'appareil.
- `adb shell <commande>` : exécute une commande sur l'appareil.
- `adb logcat` : affiche les logs en continu (bloquant — l'agent utilise
  `adb logcat -d -t N` qui dump les N dernières lignes puis se termine).
- `adb logcat -c` : vide le tampon de logs.
- `adb reboot` : redémarre l'appareil.

## Dépannage

- `adb kill-server` puis `adb start-server` : réinitialise le démon ADB.
- Plusieurs appareils : cibler avec `adb -s <numéro_série> <commande>`.
- Logs d'un crash : `adb logcat -d -t 200 | findstr FATAL`.

## Dans l'agent

Les commandes `adb install`, `adb push`, `adb pull` et `adb shell` demandent
toujours confirmation. Les fichiers locaux push/pull sont vérifiés par
`safe_path` et doivent rester dans WORKSPACE_ROOT.
