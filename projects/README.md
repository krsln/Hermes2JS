# Test Projects

[Expo – Create your first app](https://docs.expo.dev/tutorial/create-your-first-app/)

## React Native (Stable)

| React Native Version     | Hermes Bytecode Version (HBC) | Notes / Status                                 |
|--------------------------|-------------------------------|------------------------------------------------|
| React Native 0.88        | Version 99                    | Hermes V1                                      |
| React Native 0.87        | Version 98                    | Hermes V1 (default)                            |
| React Native 0.84 – 0.86 | Version 98                    | Hermes V1 (default)                            |
| React Native 0.83        | Version 96 / 98               | Legacy Hermes (default) / Hermes V1 (optional) |
| React Native 0.73 – 0.82 | Version 96                    | Legacy Hermes                                  |
| React Native 0.72        | Version 94                    | Legacy Hermes                                  |
| React Native 0.71        | Version 90                    | Legacy Hermes                                  |

**Note:** React Native 0.83 supports both Legacy Hermes and Hermes V1. The bytecode version depends on the selected
engine.

## Expo SDK (Stable)

[Expo SDK Reference](https://docs.expo.dev/versions/latest/)

| React Native | Expo SDK | Command                                                                   |
|--------------|----------|---------------------------------------------------------------------------|
| 0.88         | 58       | `npx create-expo-app@latest hermes-test-sdk-58 --template default@sdk-58` |
| 0.86         | 57       | `npx create-expo-app@latest hermes-test-sdk-57 --template default@sdk-57` |
| 0.85         | 56       | `npx create-expo-app@latest hermes-test-sdk-56 --template default@sdk-56` |
| 0.83         | 55       | `npx create-expo-app@latest hermes-test-sdk-55 --template default@sdk-55` |

**Note:** Expo SDK 58 targets React Native 0.88. React Native 0.87 does not have a corresponding stable Expo SDK in this
table.

## Create Test Projects

```shell
# HBC Version 99 (Hermes V1)
npx create-expo-app@latest hermes-test-sdk-58 --template default@sdk-58

# HBC Version 98 (Hermes V1)
npx create-expo-app@latest hermes-test-sdk-57 --template default@sdk-57

# HBC Version 98 (Hermes V1)
npx create-expo-app@latest hermes-test-sdk-56 --template default@sdk-56

# HBC Version 96 (Legacy Hermes)
npx create-expo-app@latest hermes-test-sdk-55 --template default@sdk-55
```

## Notes

```bash
# Create a project named StickerSmash
npx create-expo-app@latest hermes-test-app

# CLI will prompt you to choose a template. Select SDK 57.
Select an Expo SDK version > SDK 57

# Navigate to the project directory
cd HermesTestApp

# ls -ld node_modules
# sudo chown -R $(whoami):staff node_modules
```


## References

- [Expo SDK Versions](https://docs.expo.dev/versions/latest/)
- [Expo SDK 58 Release Notes](https://expo.dev/changelog/sdk-58)
- [React Native 0.88 Release Notes](https://reactnative.dev/blog/2026/10/19/react-native-0.88)
- [Hermes Release Guide](https://github.com/reactwg/react-native-releases/blob/main/docs/guide-hermes-release.md)