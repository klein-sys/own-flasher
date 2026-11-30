# FlashDock v1.7.5 for Linux Mint XFCE

This source preview targets **Linux Mint 22.x XFCE on x64 PCs**. Check your system with `uname -m` (it should show `x86_64`). Linux Mint 22 is based on Ubuntu 24.04. [Linux Mint release list](https://linuxmint.com/download_all.php)

## Set up and launch

Extract the whole source ZIP into a writable folder. Open a terminal in the folder that contains `setup-linux.sh`.

On Mint, install the Python environment and Qt desktop libraries through the package manager. If package installation requires administrator rights, use an account authorized to manage that PC.

```sh
sudo apt install python3-venv libegl1 libgl1 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 libxcb-util1 libxcb-xinerama0
sh setup-linux.sh
sh run-linux.sh
```

Setup downloads the Qt Python wheel into `.venv-linux` alongside the app. Run FlashDock as your regular user. XFCE uses Qt's X11 platform plugin for the desktop window. [Qt Linux prerequisites](https://doc.qt.io/qt-6.12/linux-requirements.html)

## Connect a phone

For detection and logs, install Linux ADB and Fastboot through the package manager:

```sh
sudo apt install adb fastboot android-sdk-platform-tools-common
```

Connect an authorized phone over USB and accept Android's USB debugging prompt. If the phone is missing, check the output of `adb devices` and verify that your user has access to the device. For screen mirroring, install a current Linux version of scrcpy from its official project and put it on your PATH. [Android ADB](https://developer.android.com/tools/adb) · [Official scrcpy Linux setup](https://github.com/Genymobile/scrcpy/blob/master/doc/linux.md)

## Preview scope

The Linux preview offers device detection, APK inspection, logs, and access to separately installed scrcpy. FlashDock's device write controls are disabled in the Linux preview, including app installation, partition flashes, root, and recovery operations. The Tools screen directs users to Linux packages and hides the Windows driver installers.

The source release has a separate GitHub prerelease. The Windows v1.7.4 release remains the stable Windows download. A native Mint XFCE desktop session and a physical USB connection still need validation.
