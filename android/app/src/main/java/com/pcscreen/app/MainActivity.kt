package com.pcscreen.app

import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.pcscreen.app.data.DeviceRepository
import com.pcscreen.app.data.FirebaseAuthRepository
import com.pcscreen.app.ui.auth.LoginScreen
import com.pcscreen.app.ui.devices.DeviceListScreen
import com.pcscreen.app.ui.theme.PCScreenTheme
import com.pcscreen.app.ui.viewer.ViewerScreen

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            PCScreenTheme {
                val navController = rememberNavController()
                val authRepo = remember { FirebaseAuthRepository() }
                val deviceRepo = remember { DeviceRepository() }
                val currentUser by authRepo.observeAuthState().collectAsState(initial = authRepo.currentUser)

                val startDest = if (authRepo.currentUser != null) "devices" else "login"

                NavHost(
                    navController = navController,
                    startDestination = startDest,
                ) {
                    composable("login") {
                        LoginScreen(
                            authRepository = authRepo,
                            onSignedIn = {
                                navController.navigate("devices") {
                                    popUpTo("login") { inclusive = true }
                                }
                            },
                        )
                    }

                    composable("devices") {
                        DeviceListScreen(
                            userEmail = currentUser?.email.orEmpty(),
                            deviceRepository = deviceRepo,
                            onSelectDevice = { device ->
                                val encName = Uri.encode(device.name)
                                val encUrl = Uri.encode(device.tunnelUrl)
                                navController.navigate("viewer/${device.id}?name=$encName&url=$encUrl")
                            },
                            onSignOut = {
                                authRepo.signOut()
                                navController.navigate("login") {
                                    popUpTo("devices") { inclusive = true }
                                }
                            },
                        )
                    }

                    composable(
                        route = "viewer/{deviceId}?name={name}&url={url}",
                        arguments = listOf(
                            navArgument("deviceId") { type = NavType.StringType },
                            navArgument("name") { type = NavType.StringType; defaultValue = "PC" },
                            navArgument("url") { type = NavType.StringType; defaultValue = "" },
                        ),
                    ) { backStackEntry ->
                        val deviceId = backStackEntry.arguments?.getString("deviceId").orEmpty()
                        val name = Uri.decode(backStackEntry.arguments?.getString("name").orEmpty())
                        val tunnelUrl = Uri.decode(backStackEntry.arguments?.getString("url").orEmpty())
                        val devicesResult by deviceRepo.observeDevices().collectAsState(initial = null)
                        val liveName = devicesResult?.getOrNull()
                            ?.firstOrNull { it.id == deviceId }
                            ?.name
                            ?.takeIf { it.isNotBlank() }
                            ?: name.ifBlank { "PC" }

                        ViewerScreen(
                            deviceName = liveName,
                            tunnelUrl = tunnelUrl,
                            onBack = { navController.popBackStack() },
                        )
                    }
                }
            }
        }
    }
}
