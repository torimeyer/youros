import type { CapacitorConfig } from '@capacitor/cli'

const config: CapacitorConfig = {
  appId: 'com.getyouros.companion',
  appName: 'yourOS',
  webDir: 'dist-ios',
  backgroundColor: '#0e1320',
  ios: {
    path: '../ios',
    scheme: 'App',
    contentInset: 'never',
  },
  server: {
    iosScheme: 'capacitor',
  },
  plugins: {
    Keyboard: {
      resize: 'none' as never,
    },
    PushNotifications: {
      presentationOptions: ['badge', 'sound', 'alert'],
    },
  },
}

export default config
