# adaptive-dpi für Android – Benutzerhandbuch

[Русский](USER_GUIDE_RU.md) · [English](USER_GUIDE_EN.md) · [Español](USER_GUIDE_ES.md) · Deutsch

Die Oberfläche des Builds aus `main` ist auf Russisch. Die deutschen Bezeichnungen stammen aus dem lokalen Kandidaten 2.4g. Hinweise zur Verfügbarkeit stehen beim jeweiligen Schritt.

## 1. Was die App macht

adaptive-dpi arbeitet direkt auf Ihrem Gerät mit der VPN-Funktion von Android. Dafür brauchen Sie weder Root-Zugriff noch einen externen VPN-Server.

Die App bietet eine VPN-Testsitzung, experimentelle Übertragungsmodi und Werkzeuge zur Diagnose. Ob die gewünschte Website oder App funktioniert, prüfen Sie am erwarteten Inhalt. Selbst bei einer aktiven VPN-Sitzung und Datenverkehr in beide Richtungen kann dieser Inhalt fehlen. Auch eine andere öffentliche IP-Adresse oder der Zugriff auf regional beschränkte Inhalte sind damit nicht garantiert.

### Navigation

Im Build aus `main` befindet sich das Menü unten. Im lokalen Kandidaten 2.4g kann es je nach Fenstergröße auch an der Seite erscheinen.

| Bereich | Was Sie dort tun können |
| --- | --- |
| **Startseite** | VPN-Status prüfen, eine Testsitzung starten oder das VPN stoppen. |
| **Diagnose** | Ereignisse, Fehler und Übertragungswerte prüfen und einen Bericht vorbereiten. |
| **Einstellungen** | Das Erscheinungsbild ändern, die Android-Einstellungen für Benachrichtigungen öffnen und experimentelle Modi sowie App-Informationen finden. |

### Einstellungen

Im Build aus `main` stehen Design und Benachrichtigungseinstellungen direkt unter **Einstellungen** («Настройки»). Das Handbuch finden Sie über **Über die App → Projekt auf GitHub** («О приложении → Проект на GitHub») im [Dokumentationsabschnitt der README](../README.md#документация).

**Lokaler Kandidat 2.4g.** Die Einstellungen sind in Abschnitte gegliedert.

- **Erscheinungsbild** enthält Design, Farbpalette und den schwarzen Hintergrund für das dunkle Design.
- **Benachrichtigungen** erklärt Dienst- und Fehlerbenachrichtigungen. **Benachrichtigungen einstellen** öffnet nach Möglichkeit die Android-Benachrichtigungseinstellungen für adaptive-dpi.
- **Entwickleroptionen** enthält die experimentellen Modi. In Abschnitt 4 steht, welche Verbindungen diese Modi erfassen.
- **Über die App** zeigt Version und Build. Dort finden Sie **Projekt auf GitHub** und die Links unter **Lizenzen**. Wenn ein Link nicht geöffnet werden kann, erscheint „Link konnte nicht geöffnet werden“.
- **Sprache** ist im lokalen Kandidaten 2.4g verfügbar. Wählen Sie Deutsch oder eine andere angebotene Sprache. **Wie auf dem Telefon** folgt der Sprachreihenfolge des Geräts. Wenn keine der angebotenen Sprachen passt, verwendet der Kandidat Russisch.

Mit **Zurück zu den Einstellungen** oder der Android-Zurück-Aktion verlassen Sie einen Einstellungsbereich. Aus dem Einstellungsmenü gelangen Sie mit **Zur Startseite** oder der Android-Zurück-Aktion zur Startseite.

### Erscheinungsbild ändern

Im Build aus `main` wählen Sie das Design direkt unter **Einstellungen**. Im lokalen Kandidaten 2.4g finden Sie unter **Einstellungen → Erscheinungsbild** auch die Farbpalette und den AMOLED-Hintergrund.

- Wählen Sie unter **Design** zwischen **Systemstandard**, **Hell** und **Dunkel**. Mit **Systemstandard** folgt die App der Hell-Dunkel-Einstellung von Android.
- Wählen Sie unter **Farbpalette** zwischen **Klassisch**, **Ozean**, **Lavendel**, **Graphit** und **Bernstein**.
- **Schwarzer AMOLED-Hintergrund im dunklen Design** wirkt auch mit **Systemstandard**, wenn Android das dunkle Design verwendet.

Die App zeigt Ihre Auswahl an und speichert sie im Hintergrund. Dabei kann „Erscheinungsbild wird gespeichert…“ erscheinen. Beim nächsten Öffnen übernimmt sie den gespeicherten Stand, sofern dieser lesbar ist.

Bei einem Speicherfehler erscheint eine Meldung und die App zeigt wieder das zuletzt bestätigte Erscheinungsbild. Welche Einstellungen tatsächlich auf dem Gerät angekommen sind, kann dabei offenbleiben.

Falls die App die Einstellungen nicht lesen kann, verwendet sie das Systemdesign und die klassische Farbpalette. Tippen Sie auf **Lesen wiederholen**. Sobald das Lesen gelingt, können Sie die Optionen wieder ändern.

## 2. Berechtigungen und Ihre Entscheidungen

### VPN-Berechtigung

Beim Start kann Android fragen, ob adaptive-dpi eine VPN-Verbindung einrichten darf. Wenn Sie zustimmen, prüft die App die Berechtigung und versucht, die Sitzung zu starten.

Wenn Sie ablehnen oder die Abfrage schließen, kommt die Verbindung nicht zustande. In beiden Fällen kann „VPN-Berechtigung nicht erteilt“ erscheinen. Solange eine bereits erteilte Berechtigung verfügbar ist, kann Android die Abfrage überspringen. Ein regulärer Stopp entzieht die Berechtigung im Allgemeinen nicht.

### Wenn bereits ein anderes VPN läuft

Beim Startversuch kann „VPN erkannt. Zugehörige App unbekannt“ erscheinen.

- **Wechseln** erlaubt einen Wechselversuch. Android kann zusätzlich nach Ihrer Zustimmung fragen.
- **VPN-Einstellungen** öffnet die Systemeinstellungen für VPN-Verbindungen.
- **Abbrechen** beendet den Wechselversuch. Wählen Sie diese Option, wenn das bestehende VPN aktiv bleiben soll.

Die App kann die aktive VPN-App nicht immer ermitteln. Der Start kann auch scheitern, wenn keine Warnung erscheint.

### Wenn die VPN-Konfiguration eingeschränkt ist

„VPN-Konfiguration eingeschränkt“ bedeutet, dass Android Änderungen für Ihr aktuelles Profil beschränkt. Öffnen Sie die VPN-Einstellungen. Bei einem verwalteten Gerät kann die zuständige Administration helfen.

Falls die erwartete Android-Abfrage ausbleibt, prüfen Sie **Durchgehend aktives VPN** und **Verbindungen ohne VPN blockieren**. Welche Änderungen möglich sind, hängt von den Richtlinien für Ihr Gerät ab.

### Berechtigung für Benachrichtigungen

Ab Android 13 kann beim VPN-Start eine eigene Abfrage für Benachrichtigungen erscheinen. Sie können sie ablehnen und das VPN trotzdem starten. Einige Meldungen können dann in der Benachrichtigungsleiste fehlen.

Im Build aus `main` finden Sie **Benachrichtigungen einstellen** («Настроить уведомления») direkt unter **Einstellungen**. Im lokalen Kandidaten 2.4g liegt die Taste unter **Benachrichtigungen**. Ob Android erneut fragt, hängt von der Berechtigung und dem gespeicherten Stand ab. Nach einem Fehler beim Speichern der früheren Abfrage kann sie erneut erscheinen.

### Was Sie selbst entscheiden

Sie entscheiden, ob Sie das VPN starten, von einem anderen VPN wechseln, experimentelle Modi nutzen, Berichte speichern oder sie weitergeben. Die VPN-Berechtigung umfasst keine Weitergabe von Berichten. Sie können die Protokolle direkt in der App lesen.

## 3. VPN starten und stoppen

### Eine Sitzung starten

1. Öffnen Sie die **Startseite**.
2. Tippen Sie auf **Testsitzung starten**.
3. Entscheiden Sie bei einer Android-Abfrage, ob Sie die Verbindung erlauben.
4. Prüfen Sie den Status auf der Startseite. „Testsitzung läuft“ bestätigt den Start.

Android hat dann eine Testverbindung eingerichtet. Der Datenverkehr anderer Apps läuft in diesem Modus weiterhin über das normale Netzwerk.

### Meldungen auf der Startseite

| Meldung im lokalen Kandidaten 2.4g | Bedeutung |
| --- | --- |
| Keine aktive VPN-Sitzung dieser App | Die App hat derzeit keine aktive VPN-Sitzung. Informationen zum Ende der vorherigen Sitzung, zur Freigabe der Ressourcen und zum Datenaustausch finden Sie separat unter **Diagnose**. |
| Warten auf Berechtigung | Die App wartet auf das Ergebnis der Berechtigungsprüfung von Android. |
| VPN-Dienst wird gestartet | Der Start wurde angefordert. Die Betriebsbereitschaft ist noch offen. |
| Testsitzung läuft | Android hat die Testverbindung eingerichtet. |
| TUN-Schnittstelle erstellt. Netzwerk-Engine wird initialisiert | Die virtuelle Schnittstelle steht. Die App bereitet die Übertragung vor. |
| Netzwerk-Engine läuft | Der experimentelle Transport ist betriebsbereit. Ob Daten in beide Richtungen geflossen sind, sehen Sie unter **Diagnose**. |
| VPN-Dienst wird gestoppt | Die App beendet die Sitzung. |
| VPN-Berechtigung nicht erteilt | Android hat keine Zustimmung erhalten. Die Abfrage kann auch abgebrochen worden sein. |
| VPN-Berechtigung nicht mehr verfügbar | Die App kann die vorherige Berechtigung nicht mehr verwenden. Die genaue Ursache kann offen sein. |
| VPN konnte nicht gestartet werden | Beim Start ist ein Fehler aufgetreten. |
| VPN-Fehler | Bei einem VPN-Vorgang ist ein Fehler aufgetreten. Prüfen Sie, ob das Ende der vorherigen Sitzung bestätigt wurde. |

Ein Fehler kann vor der ersten Datenübertragung auftreten. Aus einer einzelnen Meldung lässt sich die Ursache eines Netzwerkproblems nicht ableiten.

### VPN stoppen

Tippen Sie auf der Startseite auf **VPN stoppen** oder, solange die Aktion verfügbar ist, in der Dienstbenachrichtigung auf **Stoppen**. Warten Sie, bis das VPN beendet ist. Mehrfaches Tippen beschleunigt den Vorgang nicht.

Nach einem regulären, erfolgreichen Stopp erscheint „Keine aktive VPN-Sitzung dieser App“. Bei einem Fehler achten Sie auf Warnungen zum Sitzungsende. Wenn Sie den Stopp während des Starts anfordern, kann die App noch Zeit für bereits begonnene Vorgänge benötigen.

### Wenn das Stoppen länger dauert

Eine Verzögerungswarnung weist auf einen noch laufenden Schritt hin. Der Stopp kann sich von selbst abschließen. Auch nach einem Startfehler kann eine Verzögerung auftreten, ohne dass zuvor „VPN-Dienst wird gestoppt“ angezeigt wurde.

Folgen Sie bei längerer Verzögerung dem Hinweis **VPN in Android trennen** auf der Startseite oder unter **Diagnose**.

### Wenn das Ende der vorherigen Sitzung offen ist

Wenn die Meldung zur unbestätigten Freigabe der Ressourcen erscheint, bleibt der Start einer neuen Sitzung gesperrt.

1. Öffnen Sie **Diagnose** und prüfen Sie die Angaben zum Sitzungsende.
2. Bleibt die Warnung sichtbar, tippen Sie auf **VPN-Einstellungen öffnen**.
3. Wählen Sie adaptive-dpi-android in den VPN-Einstellungen und trennen Sie die Verbindung, falls sie noch aktiv ist.
4. Hilft das nicht, erzwingen Sie den Stopp der App in den Android-Einstellungen und öffnen Sie die App erneut.
5. Prüfen Sie den aktuellen Status, bevor Sie es erneut versuchen.

Falls der Übergang zu den Systemeinstellungen scheitert, öffnen Sie die Android-Einstellungen selbst und suchen nach VPN. Wenn Android Verbindungen ohne VPN blockiert, kann der Internetzugang nach dem Stopp weiterhin gesperrt bleiben.

## 4. Welche Apps das VPN verwenden

| Modus | Betroffene Verbindungen |
| --- | --- |
| Testsitzung | Verwendet die VPN-Funktion von Android. Der Datenverkehr anderer Apps bleibt auf dem üblichen Netzwerkpfad. |
| **Experimenteller lokaler Transport** | Ausschließlich Verbindungen von adaptive-dpi selbst zu einer einzelnen privaten IPv4-Adresse. |
| **App-Datenverkehr · experimenteller Modus** | IPv4-Verbindungen der gewählten App, einschließlich TCP, UDP und DNS. |

Sie finden die experimentellen Modi unter **Einstellungen → Entwickleroptionen**. Im lokalen Modus geben Sie die **Private IPv4-Adresse des Testservers** ein und wählen **Experimentellen Transport starten**. Für eine einzelne App tragen Sie den Paketnamen in das Feld **Paketname der installierten App** ein und wählen **Transport für die App starten**. IPv6 ist im jeweiligen Modus für die betroffene App während der Sitzung blockiert.

Der Paketname ist die Android-Kennung der App und kann vom Namen unter dem Symbol abweichen. Die App muss im aktuellen Android-Profil installiert sein. Der Start braucht außerdem ein geeignetes Netzwerk und kann trotz korrekter Eingabe scheitern. Wenn das zugrunde liegende Netzwerk wegfällt oder wechselt, kann die experimentelle Sitzung enden.

Ein allgemeiner Modus für alle Apps steht in diesem Stand nicht zur Verfügung. Die Überschrift „Intelligente Umgehung“ auf der Startseite bestätigt keine automatische Wahl von Netzwerkanpassungen. Im experimentellen Modus für eine einzelne App wird keine DPI-Umgehung angewendet.

### Datenübertragung prüfen

Öffnen Sie **Diagnose** und sehen Sie unter **Netzwerk-Engine** nach.

| Meldung oder Zustand | Was die App bestätigen kann |
| --- | --- |
| Netzwerk-Engine noch nicht verbunden | Es liegen keine Transportdaten vor. Während einer Testsitzung ist das zu erwarten. |
| Netzwerk-Engine läuft. Warten auf Datenübertragung in beide Richtungen | Der Transport ist bereit. Datenaustausch in beide Richtungen ist noch nicht bestätigt. |
| Datenübertragung über TUN in beide Richtungen erfasst | Während der Sitzung wurden gesendete und empfangene Daten beobachtet. |
| Transportaktivität anhand der verfügbaren Messwerte offen | Der verfügbare Messstand bestätigt keine aktuelle Aktivität. Je nach Build kann „Transport nicht aktiv“ erscheinen. |
| Beendigung des Transports nicht bestätigt | Die verfügbaren Informationen reichen nicht aus, um das Ende des Transports zu bestätigen. |

Wenn eine Aktualisierung der Werte verspätet ist, warten Sie auf den nächsten Stand. Die Verzögerung allein belegt keinen Stillstand der Netzwerk-Engine.

Ob die Verbindung Ihnen hilft, zeigt der beabsichtigte Vorgang, etwa wenn die gewünschte Seite ihren erwarteten Inhalt anzeigt. Eine erfolgreiche sichere Verbindung bestätigt den Verbindungsaufbau. Ob der gewünschte Inhalt ankam, bleibt dabei offen. Zähler allein erklären auch nicht, warum ein Dienst nicht erreichbar ist.

## 5. Benachrichtigungen, erneutes Öffnen und Unterbrechungen

### Welche Benachrichtigungen erscheinen können

- Die **VPN-Dienstbenachrichtigung** öffnet die App und bietet, solange verfügbar, **Stoppen** an.
- **VPN vom System getrennt** kann **Erneut aktivieren** anbieten.
- Eine Benachrichtigung über einen kritischen Fehler kann **Details anzeigen** anbieten.

Ob eine Meldung erscheint, hängt von Android-Berechtigungen, den App-Einstellungen und den einzelnen Benachrichtigungskategorien ab. Die Meldung für eine experimentelle Sitzung kann den Modus nur allgemein beschreiben. Welche Verbindungen erfasst werden, sehen Sie in der App. Wiederholte Fehler können vorübergehend ohne weitere Meldung protokolliert werden.

### Wenn Android die VPN-Berechtigung entzieht

Die App beginnt, das VPN zu stoppen. Die genaue Ursache des Entzugs kann unbekannt bleiben.

Im Build aus `main` kann die Benachrichtigung vor dem Ende des Stopps erscheinen. Wenn Sie die Benachrichtigung oder die Schaltfläche zum erneuten Start antippen, fordern Sie einen neuen Startversuch an. Solange die alte Sitzung noch endet, kann dieser Versuch ausbleiben.

Warten Sie das Ende ab und starten Sie bei Bedarf eine Testsitzung auf der Startseite. Der Entzug löst keinen automatischen Neustart aus. Ein neuer Start stellt den vorherigen experimentellen Modus nicht zuverlässig wieder her.

Im integrierten lokalen Kandidaten kann die Benachrichtigung erst erscheinen, nachdem das VPN vollständig gestoppt wurde. Wenn Sie auf die Benachrichtigung tippen, öffnet sich die App, damit Sie den Status prüfen können. Tippen Sie für eine neue Sitzung auf **Erneut aktivieren**, wenn die Aktion verfügbar ist, oder starten Sie auf der Startseite eine Testsitzung. Android kann erneut nach der Berechtigung fragen.

### Was beim erneuten Öffnen passiert

Wenn der Dienst weiterlief, kann dieselbe Sitzung zu sehen sein. Das Öffnen allein startet keine neue Sitzung. Ein wiederhergestellter Bildschirm bestätigt auch keine laufende Verbindung.

Prüfen Sie nach einem Neustart des Telefons oder einem Stopp durch Android den Status auf der Startseite. Wenn das VPN aus ist und Sie es brauchen, starten Sie es selbst. Die Unterstützung für durchgehend aktives VPN ist in diesem Stand deaktiviert. Eine automatische Wiederherstellung nach einem Ausfall ist nicht verfügbar.

### Wenn eine Meldung über eine unterbrochene Sitzung erscheint

Beim erneuten Öffnen kann die App Spuren einer nicht regulär beendeten Sitzung erkennen, auch nach einem erzwungenen Stopp. Der Zeitpunkt im Protokoll kann den Moment der Erkennung angeben. Der genaue Zeitpunkt der Unterbrechung kann offen sein.

Auf der Startseite kann „Das VPN wurde wegen eines Fehlers gestoppt“ stehen, obwohl die Ursache unbekannt ist. Die separate Meldung „Die vorherige VPN-Sitzung wurde unterbrochen.“ ist im lokalen Kandidaten 2.4g der neutrale Titel der Benachrichtigung zu diesem Ereignis. Ein App-Fehler oder ein von Android gemeldeter Grund für das Prozessende belegt für sich allein nicht, dass zu diesem Zeitpunkt das VPN lief.

Bei mehreren bekannten Ereignissen wählt die App auf der Startseite eines nach Priorität aus. Wenn dort **Aktivieren** erscheint, fordert die Taste eine neue Testsitzung an. Ob sie gestartet ist, zeigt der Status auf der Startseite.

### Was das Schließen einer Meldung bewirkt

| Aktion | Wirkung |
| --- | --- |
| Kritische Benachrichtigung aus der Benachrichtigungsleiste entfernen | Die Meldung verschwindet. Der Eintrag bleibt im Protokoll, und die App vermerkt ihn dadurch nicht als zur Kenntnis genommen. |
| Kritische Benachrichtigung oder Ereignisdetails öffnen | Die verfügbaren Details werden angezeigt. Das Öffnen allein setzt keine Bestätigung. |
| Einen einzelnen Fehlerdialog schließen | Die App versucht, die Bestätigung für dieses Ereignis zu speichern. |
| Den Hinweis auf der Startseite schließen | Die App versucht, die zutreffenden Fehlermeldungen aus der verfügbaren Liste gesammelt zu bestätigen. |

Die App speichert Bestätigungen im Hintergrund. Schlägt das Speichern fehl, kann ein Hinweis nach dem erneuten Öffnen wieder erscheinen. Bei mehreren Ereignissen kann nur ein Teil der Bestätigungen angekommen sein. Der Protokolleintrag bleibt erhalten, und die Ursache des Problems besteht gegebenenfalls weiter.

Prüfen Sie beim Öffnen einer älteren Benachrichtigung Zeitpunkt und Beschreibung des angezeigten Ereignisses. Der ursprüngliche Eintrag kann bereits aus dem begrenzten Verlauf verschwunden sein. In diesem Fall kann die App einen anderen verfügbaren Fehler öffnen.

## 6. Diagnose verstehen

Unter **Diagnose** finden Sie drei Protokolle.

- Das **VPN-Ereignisprotokoll** zeigt Aktionen und Ereignisse rund um die VPN-Verbindung.
- Das **Fehlerprotokoll** enthält Angaben zu erfassten Problemen.
- Das **Transportprotokoll** beschreibt einzelne Übertragungsvorgänge.

Die App speichert einen begrenzten Verlauf. Neue Einträge können ältere verdrängen.

### VPN-Ereignisprotokoll

Tippen Sie auf ein Ereignis, um seine Details zu öffnen. Im Build aus `main` erscheinen sie in einem Dialog. Angaben wie Sitzungskennung oder Diagnosecode können fehlen.

| Stufe | Bedeutung |
| --- | --- |
| Information | Ereignisse wie der Beginn eines Startvorgangs oder das Ende einer Sitzung. |
| Warnung | Ereignisse, die Aufmerksamkeit erfordern können, etwa ein Netzwechsel oder eine abgebrochene Abfrage. |
| Fehler | Erfasste fehlgeschlagene Vorgänge oder andere Fehler. |

### Warnungen bei unvollständigen Daten

| Meldung oder Situation | Was Sie daraus schließen können |
| --- | --- |
| VPN-Ereignisprotokoll wird geladen | Die App liest noch. Warten Sie auf das Ergebnis. |
| Leeres geladenes Protokoll ohne Warnungen | Der verfügbare Verlauf enthält derzeit keine Einträge. |
| Unvollständiger Verlauf mit verfügbaren Einträgen | Nur die verfügbaren Einträge lassen sich zählen. |
| Unvollständiger Verlauf ohne verfügbare Einträge | Die Zahl der Ereignisse ist unbekannt. Auf `main` kann trotzdem gleichzeitig eine Meldung über ein leeres Protokoll erscheinen. |
| Beschädigte Einträge | Ein Teil der gespeicherten Daten konnte nicht gelesen werden. |
| Verworfene reguläre oder kritische Ereignisse | Einige Ereignisse fehlen im verfügbaren Verlauf. |
| Fehler beim Lesen oder Schreiben des Protokolls | Die Anzeige kann unvollständig sein. Einige Einträge sind nach erneutem Öffnen möglicherweise nicht mehr verfügbar. |

Addieren Sie die Zahlen für unlesbare Datensätze und verworfene Ereignisse nicht zum angezeigten Gesamtwert. Welche Ereignisse fehlen, kann unbekannt sein.

### Fehlerprotokoll

Wählen Sie einen Eintrag und öffnen Sie **Technische Details**. Dort können Zeitpunkt, Fehlerbeschreibung, betroffener Arbeitsschritt, VPN-Status und Angaben zum Ende der Sitzung stehen.

Ein Eintrag beschreibt ein zurückliegendes Ereignis und kann nach Behebung des Problems sichtbar bleiben. Eine Warnung über ein möglicherweise unvollständiges Fehlerprotokoll kann beim Wiederherstellen der Daten erscheinen. Bleibt sie sichtbar, können Sie die verfügbaren Einträge weiterhin lesen. Ein neuer, erfolgreich gespeicherter Eintrag stellt verlorene Daten nicht wieder her.

### Messwerte zur Datenübertragung

| Messwert | Bedeutung |
| --- | --- |
| TUN-Pakete | Anzahl der Pakete, die über die virtuelle Schnittstelle gesendet und empfangen wurden. |
| Byte auf dem direkten Pfad | Gesendete und empfangene Datenmenge auf dem Abschnitt zum Netzwerk. |
| Verbindungen | Anzahl der zum Messzeitpunkt erfassten aktiven Verbindungen. |
| Geöffnete/geschlossene Verbindungen | Getrennte Zähler für geöffnete und geschlossene Verbindungen. |
| Fehler | Anzahl der erfassten Fehler bei einzelnen Vorgängen. |

**Vorläufige Sitzungswerte** können sich ändern. Wenn Endwerte fehlen, können sie nach dem Stopp vorläufig bleiben. **Endgültige Sitzungswerte** beziehen sich auf die beendete Sitzung. Ob einzelne Verbindungen erfolgreich waren, geht daraus nicht hervor. Behandeln Sie fehlende Werte nicht als null.

### Transportübersicht und Transportprotokoll

Die **Transportübersicht** kann Werte der aktuellen oder der zuletzt gespeicherten Sitzung zeigen. Prüfen Sie die Bezugssitzung. Eine ältere Angabe zur „aktuellen“ Sitzung kann stehen bleiben, wenn das VPN inzwischen beendet wurde.

Fehler bei einzelnen Vorgängen werden als erwartet, unerwartet oder mit unbekannter Ursache eingeordnet. Die Zahl solcher Fehler sagt nichts darüber aus, wie viele Websites unerreichbar sind.

Die App kann Wiederholungen bündeln und Details auslassen. Die Anzahl sichtbarer Zeilen, die Zahl der Wiederholungen und die Gesamtzahl der fehlgeschlagenen Vorgänge können daher abweichen. Zunächst sind bis zu 15 verfügbare Einträge zu sehen. Über **Mehr anzeigen** öffnen Sie weitere Einträge, sofern vorhanden.

Die Summe ermittelter Dateigrößen und die Zahl der Einträge im Index sind verschiedene Messwerte. Sie können unabhängig voneinander fehlen. Der Index kann einen anderen Umfang haben als die Anzeige. Bei einem Speicherfehler belegen weder eine leere Liste noch null Byte, dass es keine Ereignisse gab. Eine teilweise ermittelte Größe bleibt auch bei null unvollständig. Auf `main` können fehlende Werte als null erscheinen. Die Diagnoseansicht des Kandidaten weist je nach Datenlage aus, welche Angabe unbekannt ist. Abweichende Werte in der Übersicht und der Netzwerk-Engine können aus unterschiedlichen Messzeitpunkten stammen.

## 7. Verlauf leeren

Für das gezielte Leeren des VPN-Ereignisprotokolls gehen Sie so vor.

1. Öffnen Sie **Diagnose**.
2. Warten Sie, bis das **VPN-Ereignisprotokoll** geladen ist.
3. Tippen Sie auf **Protokoll leeren**, falls die Taste angezeigt wird.
4. Prüfen Sie im Dialog **VPN-Ereignisprotokoll leeren?**, ob Sie den Verlauf löschen wollen. Bestätigen Sie mit **Protokoll leeren** oder wählen Sie **Abbrechen**, um ihn zu behalten. Sie können den Dialog auch schließen.

Auf `main` und im Sprachkandidaten erscheint die Taste nach dem Laden bei vorhandenen Einträgen oder einem Speicherfehler. Ein bloßer Hinweis auf verworfene Ereignisse reicht dafür nicht.

Das Leeren erfasst das gesamte VPN-Ereignisprotokoll. Bei Erfolg wird auch der gespeicherte Zähler für unlesbare Einträge dieses Protokolls zurückgesetzt.

### Was nach dem gezielten Leeren erhalten bleibt

- Fehlerprotokoll und Transportprotokoll.
- App-Einstellungen.
- Angaben über verworfene Ereignisse, solange sie noch im Arbeitsspeicher der laufenden App stehen.
- Zuvor vorbereitete Berichte.
- Gespeicherte Dokumente, geteilte Anhänge und Kopien bei Empfängern.

Wenn nach dem Leeren die Warnung über verworfene Ereignisse bleibt und die Taste verschwindet, können die alten Einträge bereits gelöscht sein. Bei „VPN-Ereignisprotokoll konnte nicht geleert werden“ ist das Löschen unbestätigt. Prüfen Sie den verfügbaren Verlauf erneut. Wenn Sie den Bildschirm nach der Bestätigung verlassen, kann das Leeren noch laufen.

### Alle Protokolle im lokalen Kandidaten leeren

Auf `main` gibt es keine eigene Bedienaktion zum Leeren des Fehler- oder Transportprotokolls. Der lokale Sprachkandidat bietet unter **Einstellungen** zusätzlich **Alle Protokolle leeren**. Prüfen Sie den Umfang im Dialog und bestätigen Sie mit **Alle Protokolle leeren** oder wählen Sie **Abbrechen**. Die App versucht, die Protokolle und die in der App vorbereiteten Berichte zu löschen. Bei bestätigtem Erfolg erscheint „Protokolle geleert“. Wenn „Das Löschen folgender Daten ist nicht bestätigt“ erscheint, beachten Sie die aufgeführten Daten. Ein bereits freigegebener externer Speichervorgang kann offenbleiben. Bereits geteilte oder extern gespeicherte Kopien können weiter bestehen.

### Wie lange die App den Verlauf aufbewahrt

VPN-Ereignisprotokoll und Transportprotokoll haben Speichergrenzen. Es gibt für sie keinen festen Zeitpunkt, zu dem alle Einträge gelöscht sind. Im Fehlerprotokoll gilt eine Altersgrenze von sieben Tagen, wenn das Alter des Eintrags zuverlässig bestimmt werden kann. Nach einem Neustart des Telefons ist das nicht immer möglich. Ältere Einträge können bei einem vollen Protokoll früher verschwinden. Manche Angaben können länger erhalten bleiben.

## 8. Diagnosedaten speichern und teilen

### Den passenden Bericht auswählen

| Was Sie brauchen | Wo Sie es finden | Inhalt |
| --- | --- | --- |
| Überblick über die Arbeit der App | **Diagnose → Diagnosedaten exportieren** | Angaben zur App und zum Gerät, VPN-Status, verfügbare Messwerte und Transportübersicht sowie VPN-Ereignisse und Fehler. |
| Einzelheiten zu einem Fehler | **Fehlerprotokoll** → Eintrag auswählen → **Technische Details** → **Fehlerbericht exportieren** | Angaben zum gewählten Ereignis. |
| Einzelheiten zur Datenübertragung | **Transportprotokoll → Transportprotokoll exportieren** | Die Transportübersicht, sofern verfügbar, und die verfügbaren gespeicherten Transporteinträge. |

Der Hinweis auf der Startseite kann **Bericht zu einem Ereignis exportieren** anbieten. Er bereitet den Bericht zum angezeigten Ereignis vor. Detaillierte Transporteinträge exportieren Sie separat. Die verfügbare Transportübersicht kann auch im allgemeinen Bericht stehen.

### Was Sie vor dem Teilen prüfen können

Über **Diagnosedaten exportieren** erscheint der Text des allgemeinen Berichts. Sie können ihn vor **Speichern** oder **Teilen** durchlesen. Einen einzelnen Fehlerbericht können Sie bereits unter **Technische Details** lesen.

Auf `main` ist beim Export vom Hinweis auf der Startseite und aus dem Transportprotokoll keine vollständige Vorschau verfügbar. Speichern und prüfen Sie den Bericht bei Bedarf zuerst. Im lokalen Sprachkandidaten zeigen beide Exportwege eine Vorschau. Dort wird auch der Transportbericht vor der Auswahl der Aktion vorbereitet. Wenn Sie den Export von Neuem aufrufen, kann der Bericht einen anderen Stand enthalten.

Im integrierten lokalen Kandidaten gilt die gewählte Sprache für die Beschriftungen der Bedienelemente. Der technische Text des allgemeinen Berichts und einzelner Fehlerberichte bleibt auf Russisch. Die technische Vorschau zeigt denselben Text wie die gespeicherte oder geteilte TXT-Datei.

### Welche Angaben in einem Bericht stehen können

- Gerätemodell, Android-Version und Build-Angaben der App.
- Zeitpunkte von Ereignissen und Sitzungskennungen.
- VPN-Status und verfügbare Angaben zu den Verbindungseinstellungen von Android.
- Diagnosecodes, Messwerte und Angaben zum Arbeitsschritt, in dem ein Fehler auftrat.

Die Protokolle sind nicht für Inhalte des Netzwerkverkehrs, Passwörter, Zieladressen oder Namen aus DNS-Anfragen vorgesehen. Technische Geräte- und Ereignisdaten können dennoch vertraulich sein. Prüfen Sie den Bericht und geben Sie ihn nur an den vorgesehenen Empfänger weiter.

### Einen Bericht speichern

1. Öffnen Sie die gewünschte Berichtsart.
2. Tippen Sie auf **Speichern**.
3. Wählen Sie im Android-Dialog den Speicherort und den Dateinamen.
4. Warten Sie auf das Ergebnis.

„Bericht gespeichert“ bedeutet, dass die App den Schreibvorgang ohne gemeldeten Fehler abgeschlossen hat. Öffnen Sie die neue Textdatei am gewählten Ort. Prüfen Sie, ob sie lesbar ist und den beabsichtigten Bericht enthält. Android kann beim Anlegen einer Datei mit bereits vorhandenem Namen eine Zahl in Klammern an den neuen Namen anhängen. Falls eine Vorschau angezeigt wurde, vergleichen Sie den gespeicherten Inhalt mit ihr. [Dateien mit dem Android-Systemdialog anlegen](https://developer.android.com/training/data-storage/shared/documents-files#create-file)

Die App bereitet den allgemeinen Bericht und einzelne Fehlerberichte vorab vor. Der vorbereitete Bericht kann einen früheren Stand zeigen, auch wenn sich die Protokolle inzwischen geändert haben. Auf `main` wird der Transportbericht beim Export erstellt. Bei einem neuen Export können die Angaben abweichen.

### Einen Bericht teilen

Tippen Sie auf **Teilen**. Die ausgewählte App kann bereits bei der Auswahl Zugriff auf den Anhang erhalten. Prüfen Sie, welcher App Sie den Bericht zugänglich machen. Falls diese App nach einem Empfänger oder einer Sendebestätigung fragt, prüfen Sie Ihre Auswahl. Je nach App kann dieser Schritt entfallen. adaptive-dpi kann weder den Zugriff und das Kopieren durch die andere App noch die Zustellung oder das Lesen durch den Empfänger bestätigen. [Daten über Android an andere Apps übergeben](https://developer.android.com/develop/ui/compose/sharing/send)

Um genau die geprüfte Kopie zu verschicken, speichern und öffnen Sie den Bericht wie oben beschrieben. Öffnen Sie anschließend die App, aus der Sie die Nachricht verschicken wollen, hängen Sie diese Datei an, prüfen Sie den Empfänger und senden Sie die Nachricht.

### Was beim Abbrechen passiert

| Wann Sie abbrechen | Wirkung |
| --- | --- |
| Vor der Auswahl von **Speichern** oder **Teilen** | Der Dialog schließt sich. Die App startet keinen neuen Dateivorgang. |
| In der Android-Dateiauswahl ohne gewähltes Ziel | Die App beginnt für diese Auswahl keinen Schreibvorgang. Bei einem regulär vorbereiteten Bericht versucht sie, den vorläufigen Bericht in der App zu löschen. |
| In der Dateiauswahl bei unklarem Ausgang eines früheren Speicherversuchs | Der vorbereitete Bericht kann für einen erneuten Versuch erhalten bleiben. |
| Im Android-Teilendialog vor der App-Auswahl | Der bereits vorbereitete vorläufige Anhang kann in adaptive-dpi verbleiben. |
| Nach der App-Auswahl | Die andere App kann den Anhang bereits geöffnet oder kopiert haben. Das Schließen ihres Fensters sagt nichts über Versand, Zustellung oder Lesen aus. |
| Beim Angebot, das Speichern zu wiederholen | Die App verwirft den erneuten Versuch und stößt das Löschen des vorläufigen Berichts an. |

Wenn Sie die Exportoptionen zu einem einzelnen Fehler schließen, kehren Sie zu dessen Details zurück. Wenn Sie danach den Fehlerdialog selbst schließen, versucht die App, die Bestätigung des Ereignisses zu speichern.

### Wenn das Speichern fehlschlägt oder der Ausgang offen ist

„Bericht konnte nicht gespeichert werden“ bedeutet, dass die App beim Versuch einen Fehler festgestellt hat. Wenn der Ausgang offen ist und ein vorbereiteter Bericht verfügbar bleibt, kann die App Sie im Wiederholungsdialog auffordern, das ausgewählte Dokument zu prüfen. Ein solcher Hinweis allein bestätigt nicht, dass der Dokumentanbieter bereits Daten erhalten hat. Das Zieldokument kann leer, unvollständig oder bereits vollständig sein. Ein Exportfehler kann zusätzlich im Fehlerprotokoll stehen.

1. Öffnen und prüfen Sie zuerst das Dokument am gewählten Ort.
2. Wenn **Speichern wiederholen** angeboten wird, entscheiden Sie anhand der Datei, ob ein neuer Versuch nötig ist.
3. Verwenden Sie diese Aktion für denselben vorbereiteten allgemeinen Bericht oder Fehlerbericht, solange er verfügbar ist. Der lokale Kandidat zeigt den Dialog unter **Speichern wiederholen** an. Für einen älteren vorbereiteten Bericht kann er darin zuerst **Berichtsvorschau** anbieten. Prüfen Sie den Text und wählen Sie anschließend **Speichern** für einen neuen Dateidialog.
4. Bei „Bericht ist nicht mehr verfügbar“ bereiten Sie bei Bedarf einen neuen Bericht vor.

Die App wiederholt den Schreibvorgang nicht automatisch. Ob ein erneuter Versuch angeboten wird, hängt vom verfügbaren vorbereiteten Bericht und vom Stand des vorigen Vorgangs ab. Ein erneutes Speichern kann eine weitere externe Datei anlegen. Das Schließen des Wiederholungsdialogs hat dieselbe Wirkung wie **Abbrechen**. Wenn Sie den vorbereiteten Stand behalten wollen, berücksichtigen Sie das vor dem Schließen.

### Temporäre Dateien und externe Kopien

Beim Öffnen prüft adaptive-dpi vorläufige Berichte und Anhänge. Eine weitere Prüfung erfolgt beim Vorbereiten eines Berichts oder eines Anhangs. Dabei kann die App geeignete temporäre Dateien löschen, die älter als 24 Stunden sind. Speichergrenzen können zu einer früheren Löschung führen. Dateien zu einem noch offenen Export können länger erhalten bleiben. Die 24 Stunden sind kein garantierter Löschzeitpunkt.

Gespeicherte Dokumente und Kopien bei Empfängern bestehen unabhängig von der App. Sie bleiben beim Leeren des Protokolls, beim Abbruch eines erneuten Versuchs und beim Schließen einer Fehlermeldung erhalten. Auch wie lange eine in die Zwischenablage kopierte Fassung erhalten bleibt, kann die App nicht bestimmen.

## 9. Häufige Fragen

### Das VPN läuft. Warum funktioniert die gewünschte App trotzdem nicht?

Prüfen Sie den aktiven Modus. In einer Testsitzung laufen andere Apps auf ihrem üblichen Netzwerkpfad. Bei einem experimentellen Modus prüfen Sie unter **Diagnose** den Status, den Umfang der erfassten Verbindungen und mögliche Warnungen.

### Die App hat Daten in beide Richtungen erfasst. Funktioniert jetzt alles?

Die App hat gesendete und empfangene Daten beobachtet. Führen Sie den gewünschten Vorgang aus und prüfen Sie, ob der erwartete Inhalt ankommt.

### Warum habe ich auch nach dem VPN-Stopp keinen Internetzugang?

Nach einem regulären, erfolgreichen Stopp zeigt die Startseite „Keine aktive VPN-Sitzung dieser App“. Prüfen Sie in den Android-VPN-Einstellungen, ob Android Verbindungen ohne VPN blockiert. Auch andere Netzwerkprobleme können den Zugang verhindern.

### Warum habe ich zu einem Fehler keine Benachrichtigung erhalten?

Prüfen Sie die Berechtigung und die einzelnen Benachrichtigungskategorien. Lesen Sie das Fehlerprotokoll. Bei Wiederholungen kann eine neue Benachrichtigung ausbleiben.

### Warum erscheint eine Fehlermeldung, obwohl ich die App selbst geschlossen habe?

Die App kann erkannt haben, dass die vorige Sitzung nicht regulär endete. Die genaue Ursache lässt sich aus dem Eintrag allein nicht bestimmen.

### Warum enthält ein Bericht noch Angaben aus der Zeit vor dem Leeren?

Der Bericht kann vor dem Leeren vorbereitet worden sein. Beim gezielten Leeren des VPN-Ereignisprotokolls bleiben andere Protokolle, vorbereitete Berichte und externe Kopien erhalten.

### Was tun, wenn ich das Ergebnis einer Aktion nicht kenne?

Prüfen Sie den aktuellen Status und die Warnungen. Wenn der VPN-Stopp noch läuft, warten Sie ab. Bei längerer Verzögerung folgen Sie **VPN in Android trennen**. Solange die Freigabe der Ressourcen offen ist, ist ein neuer Start gesperrt. Die Schritte stehen in Abschnitt 3.

Wenn der Speichererfolg offen ist, prüfen Sie das gewählte Dokument vor einem neuen Versuch. Wenn Sie zum Teilen bereits eine App ausgewählt haben, kann diese Zugriff auf den Anhang haben. Das Schließen des Fensters bestätigt keinen Abbruch der Weitergabe.
