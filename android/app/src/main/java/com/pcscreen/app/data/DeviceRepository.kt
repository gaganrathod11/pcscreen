package com.pcscreen.app.data

import com.google.firebase.database.DataSnapshot
import com.google.firebase.database.DatabaseError
import com.google.firebase.database.FirebaseDatabase
import com.google.firebase.database.ValueEventListener
import com.pcscreen.app.BuildConfig
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlin.coroutines.resume

class DeviceRepository {

    private fun getDatabase(): FirebaseDatabase {
        val url = BuildConfig.FIREBASE_DB_URL.trim()
        return if (url.startsWith("https://")) {
            FirebaseDatabase.getInstance(url)
        } else {
            FirebaseDatabase.getInstance()
        }
    }

    fun observeDevices(): Flow<Result<List<DeviceEntry>>> = callbackFlow {
        val ref = getDatabase().getReference("devices")
        val listener = object : ValueEventListener {
            override fun onDataChange(snapshot: DataSnapshot) {
                val list = mutableListOf<DeviceEntry>()
                for (child in snapshot.children) {
                    val id = child.key ?: continue
                    val name = child.child("name").getValue(String::class.java) ?: id
                    val agentUid = child.child("agent_uid").getValue(String::class.java) ?: ""
                    val tunnelUrl = child.child("tunnel_url").getValue(String::class.java) ?: ""
                    val lastSeenAny = child.child("last_seen").value
                    val lastSeen = when (lastSeenAny) {
                        is Number -> lastSeenAny.toLong()
                        is String -> lastSeenAny.toLongOrNull() ?: 0L
                        else -> 0L
                    }
                    val online = child.child("online").getValue(Boolean::class.java) ?: false
                    val agentVersion = child.child("agent_version").getValue(String::class.java) ?: ""
                    val platform = child.child("platform").getValue(String::class.java) ?: "Windows"
                    list += DeviceEntry(
                        id = id,
                        name = name,
                        agentUid = agentUid,
                        tunnelUrl = tunnelUrl,
                        lastSeen = lastSeen,
                        online = online,
                        agentVersion = agentVersion,
                        platform = platform,
                    )
                }
                val now = System.currentTimeMillis() / 1000L
                val sorted = list.sortedWith(
                    compareByDescending<DeviceEntry> { it.isOnlineAt(now) }
                        .thenByDescending { it.lastSeen }
                        .thenBy { it.name.lowercase() }
                )
                trySend(Result.success(sorted))
            }

            override fun onCancelled(error: DatabaseError) {
                trySend(Result.failure(error.toException()))
            }
        }
        ref.addValueEventListener(listener)
        awaitClose { ref.removeEventListener(listener) }
    }

    suspend fun renameDevice(deviceId: String, newName: String): Result<Unit> {
        val clean = newName.trim()
        if (deviceId.isBlank() || clean.isEmpty() || clean.length > 64) {
            return Result.failure(IllegalArgumentException("Name must be 1-64 characters"))
        }
        return suspendCancellableCoroutine { cont ->
            getDatabase()
                .getReference("devices")
                .child(deviceId)
                .child("name")
                .setValue(clean)
                .addOnSuccessListener {
                    if (cont.isActive) cont.resume(Result.success(Unit))
                }
                .addOnFailureListener { err ->
                    if (cont.isActive) cont.resume(Result.failure(err))
                }
        }
    }

    suspend fun removeDevice(deviceId: String): Result<Unit> {
        if (deviceId.isBlank()) {
            return Result.failure(IllegalArgumentException("Invalid device ID"))
        }
        return suspendCancellableCoroutine { cont ->
            getDatabase()
                .getReference("devices")
                .child(deviceId)
                .removeValue()
                .addOnSuccessListener {
                    if (cont.isActive) cont.resume(Result.success(Unit))
                }
                .addOnFailureListener { err ->
                    if (cont.isActive) cont.resume(Result.failure(err))
                }
        }
    }
}
