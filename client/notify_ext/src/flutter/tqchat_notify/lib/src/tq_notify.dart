import 'dart:async';

import 'package:flet/flet.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:flutter_foreground_task/flutter_foreground_task.dart'
    hide NotificationVisibility;

/// "TqNotify" 服务控件的 Flutter 实现：
/// - flutter_local_notifications：消息通知（渠道 tqchat_messages）
/// - flutter_foreground_task：Android 前台服务常驻通知 + 保活（渠道 tqchat_service）
/// - Python 方法（init/show_message/start_keepalive/...）经 invokeMethod 进入
/// - 通知被点击经 triggerEvent("notification_tap") 回给 Python
class TqNotifyService extends FletService {
  TqNotifyService({required super.control});

  final FlutterLocalNotificationsPlugin _plugin = FlutterLocalNotificationsPlugin();
  bool _pluginReady = false;
  bool _serviceRunning = false;
  int _nextNotificationId = 1;

  static const String _messageChannelId = 'tqchat_messages';
  static const String _serviceChannelId = 'tqchat_service';

  @override
  void init() {
    super.init();
    control.addInvokeMethodListener(_invokeMethod);
  }

  @override
  void dispose() {
    control.removeInvokeMethodListener(_invokeMethod);
    super.dispose();
  }

  Future<dynamic> _invokeMethod(String name, dynamic args) async {
    debugPrint("TqNotify.$name($args)");
    try {
      switch (name) {
        case "init":
          return await _initPlugin();
        case "request_permission":
          return await _requestPermission();
        case "permission_granted":
          return await _permissionGranted();
        case "show_message":
          await _showMessage(args);
          break;
        case "start_keepalive":
          return await _startKeepalive(args);
        case "stop_keepalive":
          return await _stopKeepalive();
        default:
          debugPrint("TqNotify: unknown method $name");
      }
    } catch (e) {
      debugPrint("TqNotify error in $name: $e");
      control.triggerEvent("error", {"message": e.toString()});
    }
    return null;
  }

  // ----- flutter_local_notifications -----

  Future<void> _initPlugin() async {
    if (_pluginReady) return;
    const androidInit = AndroidInitializationSettings('@mipmap/ic_launcher');
    const iosInit = DarwinInitializationSettings(
      requestAlertPermission: false,
      requestBadgePermission: false,
      requestSoundPermission: false,
    );
    await _plugin.initialize(
      const InitializationSettings(android: androidInit, iOS: iosInit),
      onDidReceiveNotificationResponse: _onNotificationTap,
    );
    _pluginReady = true;
  }

  void _onNotificationTap(NotificationResponse response) {
    debugPrint("TqNotify tap: id=${response.id} payload=${response.payload}");
    control.triggerEvent("notification_tap", {
      "notification_id": response.id ?? -1,
      "payload": response.payload ?? "",
    });
  }

  Future<bool> _requestPermission() async {
    await _initPlugin();
    if (isAndroidMobile()) {
      final granted = await _plugin
          .resolvePlatformSpecificImplementation<
              AndroidFlutterLocalNotificationsPlugin>()
          ?.requestNotificationsPermission();
      return granted ?? false;
    } else if (isIOSMobile()) {
      final granted = await _plugin
          .resolvePlatformSpecificImplementation<
              IOSFlutterLocalNotificationsPlugin>()
          ?.requestPermissions(alert: true, badge: true, sound: true);
      return granted ?? false;
    }
    return true;
  }

  Future<bool> _permissionGranted() async {
    if (isAndroidMobile()) {
      final enabled = await _plugin
          .resolvePlatformSpecificImplementation<
              AndroidFlutterLocalNotificationsPlugin>()
          ?.areNotificationsEnabled();
      return enabled ?? false;
    }
    return true;
  }

  Future<void> _showMessage(dynamic args) async {
    await _initPlugin();
    final String title = (args?["title"] ?? "").toString();
    final String body = (args?["body"] ?? "").toString();
    final String payload = (args?["payload"] ?? "").toString();
    const details = NotificationDetails(
      android: AndroidNotificationDetails(
        _messageChannelId,
        '消息通知',
        channelDescription: '收到新消息时的提醒',
        importance: Importance.high,
        priority: Priority.high,
        visibility: NotificationVisibility.public,
      ),
      iOS: DarwinNotificationDetails(
        presentAlert: true,
        presentSound: true,
        presentBadge: true,
      ),
    );
    await _plugin.show(_nextNotificationId++, title, body, details, payload: payload);
  }

  // ----- flutter_foreground_task（Android 前台服务保活） -----

  Future<bool> _startKeepalive(dynamic args) async {
    if (!isAndroidMobile()) {
      debugPrint("TqNotify: keepalive is Android-only, skipping");
      return false;
    }
    final String title = (args?["title"] ?? "TQchat").toString();
    final String body = (args?["body"] ?? "连接保持中").toString();

    FlutterForegroundTask.init(
      androidNotificationOptions: AndroidNotificationOptions(
        channelId: _serviceChannelId,
        channelName: '运行状态',
        channelDescription: '保持 TQchat 与服务器的连接',
        channelImportance: NotificationChannelImportance.LOW,
        priority: NotificationPriority.LOW,
        playSound: false,
        enableVibration: false,
        showBadge: false,
        onlyAlertOnce: true,
      ),
      iosNotificationOptions: const IOSNotificationOptions(
        showNotification: false,
        playSound: false,
      ),
      foregroundTaskOptions: ForegroundTaskOptions(
        eventAction: ForegroundTaskEventAction.nothing(),
        allowWakeLock: true,
        allowWifiLock: true,
        autoRunOnBoot: false,
        allowAutoRestart: true,
        stopWithTask: false,
      ),
    );
    final result = await FlutterForegroundTask.startService(
      serviceTypes: const [ForegroundServiceTypes.dataSync],
      notificationTitle: title,
      notificationText: body,
      callback: tqKeepaliveCallback,
    );
    _serviceRunning = result is ServiceRequestSuccess;
    debugPrint("TqNotify start_keepalive: $_serviceRunning");
    return _serviceRunning;
  }

  Future<bool> _stopKeepalive() async {
    if (!isAndroidMobile() || !_serviceRunning) return true;
    final result = await FlutterForegroundTask.stopService();
    final ok = result is ServiceRequestSuccess;
    if (ok) _serviceRunning = false;
    return ok;
  }
}

/// 前台服务的 TaskHandler：纯保活用途，不做任何周期任务。
class _TqKeepaliveHandler extends TaskHandler {
  @override
  Future<void> onStart(DateTime timestamp, TaskStarter starter) async {}

  @override
  void onRepeatEvent(DateTime timestamp) {}

  @override
  Future<void> onDestroy(DateTime timestamp, bool isTimeout) async {}

  @override
  void onNotificationPressed() {
    // 点击常驻通知：把 app 拉回前台
    FlutterForegroundTask.launchApp();
  }
}

/// startService 的 callback：在前台服务 isolate 中执行，注册 TaskHandler。
@pragma('vm:entry-point')
void tqKeepaliveCallback() {
  FlutterForegroundTask.setTaskHandler(_TqKeepaliveHandler());
}
