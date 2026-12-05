# Skyrim Mod Checker

A small Windows program that reads a Vortex-managed Skyrim Special Edition / Anniversary Edition install and lists mods that are redundant or broken. It only reads files and never changes anything.

## What it checks

| Level | Check |
|---|---|
| PROBLEM | SKSE plugins built for a different game version |
| PROBLEM | SKSE plugins that only work on old SE (1.5.97) |
| PROBLEM | Missing Address Library file for your game version |
| PROBLEM | Plugins whose masters are missing or disabled |
| PROBLEM | The same Nexus mod installed twice |
| REVIEW | Similar mods from different pages that both add plugins or SPID/KID files |
| REVIEW | Mods where every file is overwritten (they do nothing) |
| INFO | Mods that are 90%+ overwritten |
| INFO | Disabled mods still in staging, with sizes |
| INFO | Files in Data that Vortex doesn't manage |

## How to use

1. Deploy in Vortex first.
2. Run `ModChecker.exe`. It finds the Data folder automatically. If it can't, it asks you to paste the path.
3. The report opens as `ModChecker_Report.txt`, saved next to the program.

Optional switches:

```
ModChecker.exe --data "S:\SteamLibrary\steamapps\common\Skyrim Special Edition\Data"
ModChecker.exe --runtime 1.6.1170
```

The game version is read from the `skse64_1_x_x.dll` in the game folder. Runtime swappers that change the exe at launch are handled correctly this way.

## Getting the exe

Every upload to this repository builds the program automatically. Go to the **Actions** tab, open the latest run, and download **ModChecker** under *Artifacts*.
