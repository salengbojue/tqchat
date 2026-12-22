import 'package:flutter/material.dart';
import 'package:flutter_webrtc/flutter_webrtc.dart';
import 'package:flet/flet.dart';

/// "WebRTCCall" 控件的 Flutter 实现：
/// - 管理 RTCPeerConnection / 本地媒体流 / 双端视频渲染器
/// - Python 方法（start/create_offer/...）经 invokeMethod 进入
/// - ICE candidate、连接状态、远端就绪、错误经 triggerEvent 回给 Python
class WebRTCCallControl extends StatefulWidget {
  final Control control;

  const WebRTCCallControl({super.key, required this.control});

  @override
  State<WebRTCCallControl> createState() => _WebRTCCallControlState();
}

class _WebRTCCallControlState extends State<WebRTCCallControl> {
  RTCPeerConnection? _pc;
  MediaStream? _localStream;
  MediaStream? _remoteStream;
  RTCVideoRenderer? _localRenderer;
  RTCVideoRenderer? _remoteRenderer;
  bool _started = false;
  bool _remoteReady = false;
  bool _disposed = false;

  @override
  void initState() {
    super.initState();
    widget.control.addInvokeMethodListener(_invokeMethod);
  }

  @override
  void dispose() {
    widget.control.removeInvokeMethodListener(_invokeMethod);
    _cleanup();
    super.dispose();
  }

  void _safeSetState(void Function() fn) {
    if (mounted && !_disposed) setState(fn);
  }

  Future<dynamic> _invokeMethod(String name, dynamic args) async {
    debugPrint("WebRTCCall.$name($args)");
    try {
      switch (name) {
        case "start":
          return await _start(args);
        case "create_offer":
          return await _createOffer();
        case "create_answer":
          return await _createAnswer();
        case "set_remote_description":
          return await _setRemoteDescription(args);
        case "add_ice_candidate":
          return await _addIceCandidate(args);
        case "set_audio_enabled":
          _setTrackEnabled("audio", args["enabled"] == true);
          break;
        case "set_video_enabled":
          _setTrackEnabled("video", args["enabled"] == true);
          break;
        case "switch_camera":
          await _switchCamera();
          break;
        case "dispose":
          await _cleanup();
          break;
        default:
          debugPrint("WebRTCCall: unknown method $name");
      }
    } catch (e) {
      debugPrint("WebRTCCall error in $name: $e");
      widget.control.triggerEvent("error", {"message": e.toString()});
    }
    return null;
  }

  Future<void> _start(dynamic args) async {
    if (_started) return;
    _started = true;
    _disposed = false;
    _remoteReady = false;

    final String media = (args?["media"] ?? "audio").toString();
    final bool wantVideo = media == "video";
    final List iceServers = (args?["ice_servers"] as List?) ?? const [];
    final Map<String, dynamic> config = {
      "iceServers": iceServers,
      "sdpSemantics": "unified-plan",
    };

    final Map<String, dynamic> mediaConstraints = {
      "audio": true,
      "video": wantVideo
          ? {"facingMode": "user", "width": {"ideal": 1280}, "height": {"ideal": 720}}
          : false,
    };

    _localStream = await navigator.mediaDevices.getUserMedia(mediaConstraints);

    _localRenderer = RTCVideoRenderer();
    await _localRenderer!.initialize();
    _localRenderer!.srcObject = _localStream;

    _remoteRenderer = RTCVideoRenderer();
    await _remoteRenderer!.initialize();

    _pc = await createPeerConnection(config);

    _pc!.onIceCandidate = (RTCIceCandidate candidate) {
      widget.control.triggerEvent("ice_candidate", {
        "candidate": candidate.candidate,
        "sdp_mid": candidate.sdpMid,
        "sdp_mline_index": candidate.sdpMLineIndex,
      });
    };

    _pc!.onConnectionState = (RTCPeerConnectionState state) {
      widget.control.triggerEvent("connection_state", {"state": state.name});
    };

    _pc!.onTrack = (RTCTrackEvent event) {
      debugPrint("WebRTCCall onTrack: ${event.track.kind}");
      if (event.streams.isNotEmpty) {
        _remoteStream = event.streams[0];
        _remoteRenderer?.srcObject = _remoteStream;
        _safeSetState(() => _remoteReady = true);
        widget.control.triggerEvent("remote_ready");
      }
    };

    // 双方都先 addTrack，offer/answer 里即包含收发双端，无需重协商
    for (final track in _localStream!.getTracks()) {
      await _pc!.addTrack(track, _localStream!);
    }
    _safeSetState(() {});
  }

  Future<Map<String, dynamic>> _createOffer() async {
    final desc = await _pc!.createOffer({});
    await _pc!.setLocalDescription(desc);
    final local = await _pc!.getLocalDescription();
    return {"type": local!.type, "sdp": local.sdp};
  }

  Future<Map<String, dynamic>> _createAnswer() async {
    final desc = await _pc!.createAnswer({});
    await _pc!.setLocalDescription(desc);
    final local = await _pc!.getLocalDescription();
    return {"type": local!.type, "sdp": local.sdp};
  }

  Future<void> _setRemoteDescription(dynamic args) async {
    await _pc!.setRemoteDescription(
      RTCSessionDescription(args["sdp"], args["type"]),
    );
  }

  Future<void> _addIceCandidate(dynamic args) async {
    final candidate = args["candidate"];
    if (candidate == null) return;
    await _pc!.addCandidate(RTCIceCandidate(
      candidate.toString(),
      args["sdp_mid"]?.toString(),
      (args["sdp_mline_index"] as num?)?.toInt(),
    ));
  }

  void _setTrackEnabled(String kind, bool enabled) {
    final tracks = kind == "audio"
        ? _localStream?.getAudioTracks()
        : _localStream?.getVideoTracks();
    for (final t in tracks ?? []) {
      t.enabled = enabled;
    }
  }

  Future<void> _switchCamera() async {
    final videoTracks = _localStream?.getVideoTracks() ?? [];
    if (videoTracks.isNotEmpty) {
      await Helper.switchCamera(videoTracks.first);
    }
  }

  Future<void> _cleanup() async {
    _disposed = true;
    _started = false;
    _remoteReady = false;
    try {
      await _pc?.close();
    } catch (_) {}
    _pc = null;
    try {
      _localStream?.dispose();
    } catch (_) {}
    _localStream = null;
    _remoteStream = null;
    try {
      await _localRenderer?.dispose();
      await _remoteRenderer?.dispose();
    } catch (_) {}
    _localRenderer = null;
    _remoteRenderer = null;
    _safeSetState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final bool showRemote = widget.control.get("show_remote", true)!;
    final bool showLocal = widget.control.get("show_local", true)!;
    final bool mirror = widget.control.get("mirror_local", true)!;
    final color = widget.control.get("fill_color", Colors.black)!;

    Widget remoteView = Container(color: color);
    if (showRemote && _remoteReady && _remoteRenderer != null) {
      remoteView = RTCVideoView(
        _remoteRenderer!,
        objectFit: RTCVideoViewObjectFit.RTCVideoViewObjectFitCover,
      );
    } else if (showRemote) {
      // 远端未就绪：占位（铃声/加载 UI 由 Python 层叠在上面）
      remoteView = Container(color: color);
    }

    Widget? localView;
    if (showLocal && _localRenderer != null && _localStream != null) {
      localView = Positioned(
        right: 16,
        top: 48,
        width: 110,
        height: 160,
        child: ClipRRect(
          borderRadius: BorderRadius.circular(12),
          child: RTCVideoView(_localRenderer!, mirror: mirror),
        ),
      );
    }

    return Stack(
      fit: StackFit.expand,
      children: [
        remoteView,
        if (localView != null) localView,
      ],
    );
  }
}
