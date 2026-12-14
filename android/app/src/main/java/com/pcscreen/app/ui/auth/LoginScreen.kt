package com.pcscreen.app.ui.auth

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.pcscreen.app.data.FirebaseAuthRepository
import com.pcscreen.app.ui.theme.TerminalColors
import kotlinx.coroutines.launch

@Composable
fun LoginScreen(
    authRepository: FirebaseAuthRepository,
    onSignedIn: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var showPassword by remember { mutableStateOf(false) }
    var loading by remember { mutableStateOf(false) }
    var errorMsg by remember { mutableStateOf<String?>(null) }

    fun submit() {
        if (loading) return
        if (email.isBlank() || password.isEmpty()) {
            errorMsg = "Enter owner email and password."
            return
        }
        loading = true
        errorMsg = null
        scope.launch {
            authRepository.signIn(email, password)
                .onSuccess {
                    loading = false
                    onSignedIn()
                }
                .onFailure { err ->
                    loading = false
                    errorMsg = err.message ?: "Sign-in failed."
                }
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .padding(24.dp),
        contentAlignment = Alignment.Center,
    ) {
        Surface(
            modifier = Modifier.fillMaxWidth(),
            color = TerminalColors.Surface,
            shape = RoundedCornerShape(14.dp),
            border = BorderStroke(1.dp, TerminalColors.Border),
        ) {
            Column(
                modifier = Modifier.padding(22.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                Text(
                    text = "PCSCREEN // OWNER AUTH",
                    color = TerminalColors.Accent,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    fontSize = 18.sp,
                )
                Text(
                    text = "Sign in with your Firebase owner account to discover your online PCs.",
                    color = TerminalColors.TextMuted,
                    fontSize = 13.sp,
                )

                val fieldColors = OutlinedTextFieldDefaults.colors(
                    focusedBorderColor = TerminalColors.Accent,
                    unfocusedBorderColor = TerminalColors.Border,
                    focusedTextColor = TerminalColors.TextPrimary,
                    unfocusedTextColor = TerminalColors.TextPrimary,
                    cursorColor = TerminalColors.Accent,
                    focusedLabelColor = TerminalColors.Accent,
                    unfocusedLabelColor = TerminalColors.TextMuted,
                )

                OutlinedTextField(
                    value = email,
                    onValueChange = { email = it },
                    label = { Text("Owner Email") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                    colors = fieldColors,
                    keyboardOptions = KeyboardOptions(
                        keyboardType = KeyboardType.Email,
                        imeAction = ImeAction.Next,
                    ),
                )

                OutlinedTextField(
                    value = password,
                    onValueChange = { password = it },
                    label = { Text("Password") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                    colors = fieldColors,
                    visualTransformation = if (showPassword) VisualTransformation.None else PasswordVisualTransformation(),
                    trailingIcon = {
                        IconButton(onClick = { showPassword = !showPassword }) {
                            Icon(
                                imageVector = if (showPassword) Icons.Filled.VisibilityOff else Icons.Filled.Visibility,
                                contentDescription = "Toggle password",
                                tint = TerminalColors.TextMuted,
                            )
                        }
                    },
                    keyboardOptions = KeyboardOptions(
                        keyboardType = KeyboardType.Password,
                        imeAction = ImeAction.Done,
                    ),
                    keyboardActions = KeyboardActions(onDone = { submit() }),
                )

                if (errorMsg != null) {
                    Text(
                        text = errorMsg!!,
                        color = TerminalColors.Error,
                        fontFamily = FontFamily.Monospace,
                        fontSize = 12.sp,
                    )
                }

                Spacer(modifier = Modifier.height(4.dp))

                Button(
                    onClick = { submit() },
                    enabled = !loading,
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(48.dp),
                    shape = RoundedCornerShape(10.dp),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = TerminalColors.Accent,
                        contentColor = TerminalColors.Bg,
                    ),
                ) {
                    if (loading) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(20.dp),
                            color = TerminalColors.Bg,
                            strokeWidth = 2.dp,
                        )
                    } else {
                        Text(
                            text = "SIGN IN",
                            fontFamily = FontFamily.Monospace,
                            fontWeight = FontWeight.Bold,
                        )
                    }
                }
            }
        }
    }
}
