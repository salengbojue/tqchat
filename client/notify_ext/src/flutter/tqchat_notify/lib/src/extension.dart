import 'package:flet/flet.dart';

import 'tq_notify.dart';

class Extension extends FletExtension {
  @override
  FletService? createService(Control control) {
    switch (control.type) {
      case "TqNotify":
        return TqNotifyService(control: control);
      default:
        return null;
    }
  }
}
