import 'package:flet/flet.dart';
import 'package:flutter/widgets.dart';

import 'webrtc_call.dart';

class Extension extends FletExtension {
  @override
  Widget? createWidget(Key? key, Control control) {
    switch (control.type) {
      case "WebRTCCall":
        return WebRTCCallControl(key: key, control: control);
      default:
        return null;
    }
  }
}
