# FlashDock changelog

See [GitHub Releases](https://github.com/klein-sys/own-flasher/releases) for published downloads and release notes.

## v1.8.0 development

- Add an ADB workspace with tool and connection checks, Android 11+ wireless pairing, and device storage, traffic, nickname, and screenshot controls.
- Browse and transfer individual shared files. Review batches of third-party apps to enable or disable on the selected phone. Phone writes remain Windows-only in this milestone and require Write Armed.
- Add offline firmware checksums and OTA target review, masked log export preview, and mirroring presets with a keyboard shortcut.

## v1.7.5 Linux preview

- Add a Linux Mint XFCE source package with virtual-environment setup and launch scripts.
- Discover Linux ADB, Fastboot, and scrcpy on PATH. Show Linux setup guidance and hide Windows driver and tool installers.
- Keep device writes unavailable in the preview while exposing detection, APK inspection, logs, and mirroring.

## v1.7.4

- Publish separate Windows x64 and developer ZIPs with SHA-256 checksums.
- Use a single local packaged executable path and a launcher that works from a checkout or an extracted ZIP.
- Add project-local Python setup and stage builds before replacing the current output.

## v1.7.3

- Keep install readiness and **Arm Write** visible while scrolling through package options.
- Review the target device, selected package, incoming and installed versions, and enabled options before installing.
- Leave automatic runtime permission grants and version downgrades off by default.
- Show actionable package and install errors with a **Copy Details** button.

## v1.7.2

- Validate packages in the background and block installation when an archive contains unreadable entries.
- Preserve the selected APK during validation.

## v1.7.1

- Allow drag-and-drop and file browsing for packages and recovery ZIPs while Write is Safe.
- Require Write to be armed and the device to be in the appropriate ADB mode before installing.

## v1.7.0

- Group 16 tools into four workflow sheets with Pearl Light and Obsidian Dark themes.
- Show connection status and reported device telemetry in the top bar. Return Write to Safe when the device or connection mode changes.
- Add a Windows launcher for running from source.

## Earlier versions

- [v1.6.1](RELEASE_NOTES_v1.6.1.md)
- [v1.6.0](RELEASE_NOTES_v1.6.0.md)
- [v1.5.0](RELEASE_NOTES_v1.5.0.md)
