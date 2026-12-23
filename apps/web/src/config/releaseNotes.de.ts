import type { ReleaseNote } from './releaseNotes';

export const germanReleaseNotes: ReleaseNote[] = [
  {
    version: '4.15.0',
    date: '2026-12-23',
    title: 'Richtlinie für inaktive Konten in BillManager Cloud',
    sections: [
      { heading: 'Verbesserungen', items: [
        'BillManager Cloud entfernt künftig Konten, die 180 Tage lang niemand nutzt. Der Kontoinhaber erhält mindestens 30 Tage vorher eine E-Mail, und eine Anmeldung erhält das Konto. Konten mit Pro und selbst gehostete Server sind nicht betroffen.',
      ] },
    ],
  },
  {
    version: '4.14.0',
    date: '2026-12-17',
    title: 'Pro über den App Store und Google Play',
    sections: [
      { heading: 'Neue Funktionen', items: [
        'Ein Pro-Abo aus der iOS-App, der Android-App oder von der Website schaltet Pro jetzt überall frei.',
        'Die Abrechnungsseite zeigt, wenn Ihr Abo im App Store oder bei Google Play verwaltet wird, mit einem Link zur Verwaltung dort.',
      ] },
      { heading: 'Fehlerbehebungen', items: [
        'Der Server stellt seine Datenbankverbindungen nach einem Datenbankneustart wieder her, statt Fehler zurückzugeben.',
      ] },
    ],
  },
  {
    version: '4.13.9',
    date: '2026-12-08',
    title: 'Passkey-Korrektur und Sicherheitsupdates',
    sections: [
      { heading: 'Fehlerbehebungen', items: [
        'Das Hinzufügen eines Passkeys schlägt nicht mehr mit einem Serverfehler fehl, wenn Ihr Konto bereits einen Passkey hat.',
      ] },
      { heading: 'Sicherheit', items: [
        'Server- und Web-Abhängigkeiten wurden aktualisiert, darunter eine gepatchte Bibliothek für Dateisperren und die neueste Authlib-Version.',
      ] },
    ],
  },
  {
    version: '4.13.8',
    date: '2026-12-04',
    title: 'Aktualisierungen für Web und Server',
    sections: [{ heading: 'Aktualisierungen', items: [
      'Die Web-Abhängigkeiten, die Bibliotheken für Stripe-Zahlungen und die optionale Absturzberichterstattung des Servers wurden aktualisiert.',
    ] }],
  },
  {
    version: '4.13.7',
    date: '2026-11-15',
    title: 'Anmeldung in der iOS-App und Aktualisierungen',
    sections: [
      { heading: 'Fehlerbehebungen', items: [
        'Die Anmeldung mit Apple aus der iOS-App kehrt jetzt zur App zurück, statt auf einer Webseite zu enden. Dies gilt ab der nächsten Version der iOS-App',
      ] },
      { heading: 'Sicherheit', items: [
        'Aktualisierte Server-Abhängigkeiten, darunter Gunicorn, das Stripe-SDK, psycopg, Sentry und Resend, sowie Web-Abhängigkeiten',
      ] },
    ],
  },
  {
    version: '4.13.6',
    date: '2026-11-09',
    title: 'Erneutes Abonnieren und Abrechnungsdaten',
    sections: [
      { heading: 'Fehlerbehebungen', items: [
        'Ist Ihr Pro-Abo beendet, bietet die Abrechnungsseite wieder „Pro wählen“ an, damit Sie im Web erneut abonnieren können',
        'Ein Abo, das Aufmerksamkeit braucht, etwa bei einer überfälligen Zahlung, erhält jetzt eine klare Meldung, die auf das Abrechnungsportal verweist, wenn Sie es öffnen können',
        'Beendete Abos zeigen kein vergangenes Verlängerungsdatum mehr, und ein Abo mit geplanter Kündigung zeigt „Endet am“ statt „Verlängert sich am“',
      ] },
      { heading: 'Sicherheit', items: [
        'Aktualisierte Server-Abhängigkeiten, darunter Authlib, psycopg, Sentry und Resend, sowie Web-Abhängigkeiten',
      ] },
    ],
  },
  {
    version: '4.13.5',
    date: '2026-11-03',
    title: 'Genaue Tarifnutzung',
    sections: [
      { heading: 'Fehlerbehebungen', items: [
        'Die Tarifnutzung zählt bei Pro, wo Rechnungen unbegrenzt sind, jetzt Ihre aktiven Rechnungen, statt in der mobilen App 0 anzuzeigen',
      ] },
    ],
  },
  {
    version: '4.13.4',
    date: '2026-11-02',
    title: 'Klarer Pro-Checkout und Abrechnungskorrekturen',
    sections: [
      { heading: 'Verbesserungen', items: [
        'Die Abrechnungsseite zeigt vor dem Checkout den Pro-Preis und die automatische Verlängerung, mit Links zu den AGB und zur Datenschutzrichtlinie',
        'Nach der Rückkehr vom Checkout wird das Ergebnis bestätigt: Nach einer abgeschlossenen Zahlung wird auf die Aktivierung von Pro gewartet, und ein abgebrochener Checkout bestätigt, dass nichts berechnet wurde',
        'Der Hinweis zum Testzeitraum erklärt, dass ein Abonnement während der kostenlosen Testphase diese beendet und die kostenpflichtige Abrechnung sofort beginnt',
        'Auf der Abrechnungsseite sieht nur der Kontoinhaber „Pro wählen“; andere Benutzer des Kontos sehen einen Hinweis, dass der Kontoinhaber die Abrechnung verwaltet',
        'Web- und Server-Abhängigkeiten aktualisiert, darunter das Stripe SDK 16.1 und Mantine 9.7.4',
      ] },
      { heading: 'Fehlerbehebungen', items: [
        'Von Stripe gemeldete Verlängerungen aktualisieren jetzt den Tarifstatus und den Abrechnungszeitraum, und fehlgeschlagene Zahlungen markieren das Abonnement als überfällig',
        'Kunden, deren früheres Abonnement beendet wurde, können Pro erneut abonnieren',
        'Konten mit einem Abonnement, das Aufmerksamkeit erfordert, etwa wegen einer überfälligen Zahlung, werden zum Abrechnungsportal geleitet, statt ein zweites Abonnement abzuschließen',
        'Eine verspätete Rechnung kann ein gekündigtes Abonnement nicht mehr wieder öffnen',
        'Ein abgebrochener erster Checkout zeigt keinen ausstehenden Tarif mehr an, und der Kontoinhaber kann weiterhin „Pro wählen“',
      ] },
      { heading: 'Sicherheit', items: [
        'Die Abhängigkeiten joserfc, pyasn1 und follow-redirects wurden aktualisiert',
      ] },
    ],
  },
  {
    version: '4.13.3',
    date: '2026-10-29',
    title: 'Kontotrennung und Sitzungswiederherstellung',
    sections: [
      { heading: 'Fehlerbehebungen', items: [
        'Alle Anmeldeverfahren erkennen Kontoinhaber einheitlich; verwaltete Benutzer sehen keine Bedienelemente nur für Kontoinhaber mehr',
        'Beim Wechsel von Konto oder Rechnungsgruppe werden alte Rechnungen entfernt und verspätete Antworten der vorherigen Ansicht ignoriert',
        'Sitzungen werden wiederhergestellt, wenn die ausgewählte Rechnungsgruppe entfernt wurde oder sich Zugriffsrechte geändert haben',
        'Abonnementänderungen melden ihre bereits bestehende sofortige Wirkung und aktualisieren den lokalen Tarif nach Bestätigung des Zahlungsanbieters',
        'Veröffentlichungsdaten zeigen in allen Zeitzonen den richtigen Kalendertag',
        'Abgesicherte Ausgleichszahlungen lehnen veraltete Versionen und geänderte Fälligkeiten ab, statt bestehende Zahlungen rückgängig zu machen',
        'Anfragen für geteilte Zahlungen übermitteln ausdrücklich „bezahlt“ oder „unbezahlt“, sodass eine Wiederholung nach verlorener Antwort keine erfasste Änderung umkehrt',
        'Geteilte Zahlungsaktionen im Web behalten bei Wiederholungen ihre ursprüngliche Anfrage und ignorieren Klicks oder Antworten aus einem vorherigen Konto, einer vorherigen Gruppe oder Ansicht',
        '„Abonnement verwalten“ wird ausgeblendet, wenn die Abrechnungsverwaltung nicht verfügbar ist, etwa bei lokal gewährtem Pro',
      ] },
      { heading: 'Sicherheit', items: [
        'Die msgpack-Abhängigkeit des Servers wurde aktualisiert',
      ] },
    ],
  },
  {
    version: '4.13.2',
    date: '2026-10-22',
    title: 'Insights-Zeiträume und Summen geteilter Rechnungen',
    sections: [
      { heading: 'Fehlerbehebungen', items: [
        'Mobile Insights: Zeiträume von 6 Monaten, 12 Monaten und Jahr liefern jetzt echte Summen und Prognosen und berücksichtigen jede Wiederholung',
        'Mobile Analysen: 6 und 12 Monate sind die nächsten Monate ab heute, Jährlich ist das Kalenderjahr, und der Cashflow behält bereits erfasste Zahlungen dieses Monats',
        'Jahres-, Monatsvergleichs- und Kontostatistiken zählen Zahlungen zu geteilten Rechnungen in der richtigen Richtung',
      ] },
      { heading: 'Verbesserungen', items: [
        'Die Absturzberichterstattung der mobilen App ist für Entwickler dokumentiert',
        'Web-, Server- und Mobile-Abhängigkeiten aktualisiert, darunter sentry-sdk 2.72, authlib 1.9.1 und Sicherheits-Patch-Releases',
      ] },
    ],
  },
  {
    version: '4.13.1',
    date: '2026-10-13',
    title: 'Abrechnungs-Webhook-Fix und Abhängigkeitsaktualisierung',
    sections: [
      { heading: 'Fehlerbehebungen', items: [
        'Stripe-Webhooks werden wieder verarbeitet: Checkout-Abschluss, Verlängerungen, Kündigungen und Tarifwechsel werden jetzt auf Ihr Konto angewendet',
        'Abrechnungszeiträume werden korrekt aus den aktuellen Stripe-Abonnementdaten gelesen',
      ] },
      { heading: 'Verbesserungen', items: [
        'Der Checkout verwendet die aktuelle Stripe-API und bleibt auf Kartenzahlung beschränkt',
        'Web- und Server-Abhängigkeiten aktualisiert, darunter Mantine 9.7, Stripe 16 und Sicherheits-Patch-Releases',
      ] },
    ],
  },
  {
    version: '4.13.0',
    date: '2026-09-30',
    title: 'Pro-Tarif und zuverlässige Abrechnung',
    sections: [
      { heading: 'Neue Funktionen', items: [
        'Basic und Plus werden zum Pro-Tarif: 2,99 $/Monat oder 24 $/Jahr mit unbegrenzten Rechnungen, 6 Benutzern und 3 Rechnungsgruppen',
        'Neue Konten starten mit einer 30-tägigen Pro-Testphase ohne Kreditkarte; bestehende Basic- und Plus-Abos behalten den Pro-Zugang',
      ] },
      { heading: 'Verbesserungen', items: [
        'Stripe-Webhooks werden zuverlässig erfasst und verarbeitet; bei unvollständiger Zahlungskonfiguration schlägt die Abrechnung sicher fehl',
        'Abgebrochene oder geänderte Checkouts gleichen den Tarifzugang jetzt korrekt ab',
        'Selbst gehostete Server können datenschutzgefilterte Absturzberichte aktivieren; ohne Konfiguration bleiben sie aus',
      ] },
      { heading: 'Sicherheit', items: [
        'Web-, Server- und Mobile-Abhängigkeiten aktualisiert, einschließlich Korrekturen für neu veröffentlichte Sicherheitshinweise',
      ] },
    ],
  },
  {
    version: '4.12.2',
    date: '2026-09-06',
    title: 'Konto- und Mandantensicherheit',
    sections: [{ heading: 'Sicherheit', items: [
      'Eigentums- und Empfängerprüfungen für Einladungen und Rechnungsfreigaben verstärkt',
      'Sensible Änderungen und das Löschen passwortloser Konten erfordern eine erneute Identitätsbestätigung',
      'Anmeldeadressen vor administrativem Austausch geschützt und Tarifabgleich korrigiert',
      'Mobile OAuth-Rückrufe an die initiierende App gebunden und Dokumentationsskripte lokal eingebunden',
      'Telemetrie-Eingang von Betreiberstatistiken und vertrauenswürdigen Bereitstellungswarnungen getrennt',
    ] }],
  },
  {
    version: '4.12.1',
    date: '2026-08-27',
    title: 'Zuverlässige mobile Passkeys',
    sections: [
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Android Digital Asset Links werden jetzt aus dem im Container verwendeten Produktions-Frontend-Build bereitgestellt',
          'Apple-App-Site-Zuordnungen verwenden dieselbe produktionssichere Pfadauflösung',
          'Fehler bei der Passkey-Überprüfung benennen häufige Konfigurations- und Anmeldeinformationsprobleme jetzt klarer',
        ],
      },
    ],
  },
  {
    version: '4.12.0',
    date: '2026-08-26',
    title: 'Vollständige Übersicht anstehender Termine',
    sections: [
      {
        heading: 'Anstehende Rechnungen',
        items: [
          'Datumsfilter zeigen jetzt jedes wiederkehrende Rechnungs- und Einzahlungsvorkommen innerhalb des ausgewählten Zeitraums an',
          'Wöchentliche, zweiwöchentliche, monatliche, vierteljährliche, jährliche und benutzerdefinierte Zeitpläne werden ab dem nächsten Fälligkeitsdatum hochgerechnet',
          'Die Zähler in der Seitenleiste berücksichtigen hochgerechnete Termine, während Bearbeitungs- und Zahlungsaktionen mit dem zugrunde liegenden wiederkehrenden Eintrag verknüpft bleiben',
        ],
      },
    ],
  },
  {
    version: '4.11.0',
    date: '2026-08-24',
    title: 'Deterministische Abhängigkeiten',
    sections: [
      {
        heading: 'Zuverlässige Builds',
        items: [
          'Eine exakte Python-Abhängigkeitssperre wird jetzt für lokale Einrichtung, CI-Sicherheitsaudits und Produktions-Container-Builds verwendet',
          'Eine CI-Konsistenzprüfung verhindert Abweichungen zwischen den deklarierten Anforderungen und der eingecheckten Sperrdatei',
          'Gruppierte Dependabot-Aktualisierungen pflegen npm-, Python-, Docker- und GitHub-Actions-Abhängigkeiten',
        ],
      },
    ],
  },
  {
    version: '4.10.0',
    date: '2026-08-24',
    title: 'Ökosystem-Migrationen',
    sections: [
      {
        heading: 'Große Bibliotheksaktualisierungen',
        items: [
          'Mantine 9, Vite 8, Vitest 4 und TypeScript 6 wurden für die unterstützten Frontend-Oberflächen validiert',
          'Stripe 15 und Gunicorn 26 wurden für den Verwaltungsdienst validiert',
          'Kompatibilitätstests sowie Audit-, Produktions-Build- und Containerprüfungen wurden für die Migrationen aktualisiert',
        ],
      },
    ],
  },
  {
    version: '4.9.0',
    date: '2026-08-24',
    title: 'Modernisierte Laufzeitumgebung',
    sections: [
      {
        heading: 'Build- und Laufzeitunterstützung',
        items: [
          'Produktions- und Entwicklungs-Builds wurden auf Node 24 LTS und Python 3.14 vereinheitlicht',
          'Explizite Node-Engine-Vorgaben verhindern Builds mit nicht unterstützten Laufzeitversionen',
          'Die vollständige Anwendung und der Multi-Architektur-Container-Build wurden mit der modernen Laufzeitbasis validiert',
        ],
      },
    ],
  },
  {
    version: '4.8.0',
    date: '2026-08-24',
    title: 'Sichere Abhängigkeitsbasis',
    sections: [
      {
        heading: 'Sicherheit und Wartung',
        items: [
          'Die unterstützten Web- und Python-Abhängigkeiten wurden ohne bekannte Sicherheitsfunde validiert',
          'Node 24 LTS, Expo SDK 57, React Native 0.86, Mantine 9 und Vite 8 bleiben die unterstützte Build-Basis',
          'Backend-, Web-, Mobil-, Sicherheits- und Containerprüfungen sind vor der Veröffentlichung des Release-Images erforderlich',
        ],
      },
    ],
  },
  {
    version: '4.7.6',
    date: '2026-08-15',
    title: 'Sicherheitsverstärkung',
    sections: [
      {
        heading: 'Sicherheit',
        items: [
          'OAuth-PKCE-Geheimnisse bleiben serverseitig, Kontoverknüpfungen sind an den angemeldeten Benutzer gebunden und E-Mail-Angaben der Anbieter müssen verifiziert sein',
          'Aktualisierungstoken, OAuth-Status und Zwei-Faktor-Herausforderungen werden atomar nur einmal verwendet; Passwortänderungen widerrufen bestehende Sitzungen',
          'Mandanten-, Freigabe-, Telemetrie-, Push-Geräte-, Anfragegrößen-, Bereitstellungs-, HTML- und CSV-Sicherheitsgrenzen wurden verstärkt',
        ],
      },
    ],
  },
  {
    version: '4.7.5',
    date: '2026-08-12',
    title: 'Abgeschlossene Android-Anmeldung',
    sections: [
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Google-Anmeldungen unter Android verwenden jetzt den nativen Credential Manager statt einer OAuth-Weiterleitung im Browser',
          'Erfolgreiche Microsoft- und Passkey-Anmeldungen kehren nicht mehr zum Anmeldevorgang zurück',
        ],
      },
    ],
  },
  {
    version: '4.7.4',
    date: '2026-08-11',
    title: 'Zuverlässige mobile Anmeldung',
    sections: [
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Google, Apple, Microsoft und konfigurierte SSO-Anbieter werden bei einer Neuinstallation vor dem Anmeldebildschirm geladen',
          'Die für Passkeys und geteilte Anmeldedaten erforderliche Android-App-Verknüpfung wurde veröffentlicht',
        ],
      },
    ],
  },
  {
    version: '4.7.3',
    date: '2026-08-06',
    title: 'Zahlungen mit Nullbetrag',
    sections: [
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Zahlungen mit Nullbetrag können wiederkehrende Rechnungen weiterstellen, wenn kein Betrag fällig ist',
          'Zahlungen mit Nullbetrag werden in Durchschnittswerten variabler Rechnungen berücksichtigt; negative und ungültige Beträge bleiben gesperrt',
          'Die mobile App verwendet nun die neuesten veröffentlichten Patch-Abhängigkeiten für Expo SDK 57',
        ],
      },
    ],
  },
  {
    version: '4.7.2',
    date: '2026-07-30',
    title: 'Ausgerichtete Dashboard-Aktionen',
    sections: [
      {
        heading: 'Verbesserungen',
        items: [
          'Die Breite des Schnellzugriff-Bereichs entspricht auf breiten Desktop-Ansichten nun der Karte für die Monatssumme',
          'Die Tabelle der anstehenden Rechnungen nutzt den verbleibenden Platz, während das Verhalten auf Tablets und Mobilgeräten erhalten bleibt',
        ],
      },
    ],
  },
  {
    version: '4.7.1',
    date: '2026-07-30',
    title: 'Kompaktes responsives Layout',
    sections: [
      {
        heading: 'Verbesserungen',
        items: [
          'Doppelte Abstände in Seitenleiste und Dashboard wurden auf skalierten Displays und schmaleren Desktop-Ansichten reduziert',
          'Übersichtssymbole und Rechnungsaktionen bleiben ausgerichtet, während breite Tabellen auf Mobilgeräten innerhalb ihres Bereichs scrollen',
        ],
      },
    ],
  },
  {
    version: '4.7.0',
    date: '2026-07-30',
    title: 'Modernisierte Anwendungsplattform',
    sections: [
      {
        heading: 'Web-Erlebnis',
        items: [
          'Die Navigations- und Oberflächengrundlagen wurden auf React Router 8 und Mantine 9 aktualisiert, während Routen, Einstellungen, Dialoge, Diagramme und Browsernavigation erhalten bleiben',
          'Die kompakte Web-Kopfzeile wurde verbessert, damit Rechnungsgruppe, Design, Administration und Abmeldung auch auf Smartphone-Bildschirmen bedienbar bleiben',
        ],
      },
      {
        heading: 'Kompatibilität und Zuverlässigkeit',
        items: [
          'React, Vite, Playwright, die DOM-Testumgebung, Expo-SDK-57-Patches, React Native, Stripe, Resend und kompatible Hilfsbibliotheken wurden aktualisiert',
          'Saubere Installationen, Web- und Mobile-Tests, Chromium-Abläufe, das Produktions-Image und PostgreSQL 17 wurden validiert; eine Datenbankmigration ist nicht erforderlich',
        ],
      },
    ],
  },
  {
    version: '4.6.1',
    date: '2026-07-24',
    title: 'Zuverlässige Währungseinstellungen',
    sections: [
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Beim Ändern der mobilen Oberflächensprache bleiben die ausgewählte Benutzerwährung und die Genauigkeit der Betragseingabe erhalten',
          'Der veröffentlichte Anmelde-API-Vertrag enthält jetzt die Benutzerwährung, die generierte Clients direkt nach der Anmeldung verwenden',
        ],
      },
    ],
  },
  {
    version: '4.6.0',
    date: '2026-07-24',
    title: 'Einheitliche Einstellungen und persönliche Währung',
    sections: [
      {
        heading: 'Einstellungen',
        items: [
          'Die vollständige Einstellungsseite mit Konto-, Benutzerverwaltungs- und Rechnungsgruppen-Tabs ist wiederhergestellt',
          'Das Anwendungsmenü öffnet die Einstellungen jetzt für Administratoren und reguläre Benutzer direkt',
        ],
      },
      {
        heading: 'Persönliche Währung',
        items: [
          'Jeder Benutzer kann seine eigene Währung im Web oder in der mobilen Anwendung auswählen und geräteübergreifend synchronisieren',
          'Bestehende Installationen übernehmen bei der Migration einmalig die bisherige Bereitstellungswährung; DEFAULT_CURRENCY wird zur Laufzeit nicht mehr benötigt',
        ],
      },
    ],
  },
  {
    version: '4.5.2',
    date: '2026-07-24',
    title: 'Kompatibilität des mobilen SDK',
    sections: [
      {
        heading: 'Verbesserungen',
        items: [
          'Die Laufzeit- und nativen Modulversionen von Expo SDK 57 wurden an die aktuelle Kompatibilitätsmatrix angepasst',
          'Die reproduzierbare mobile Kompatibilitätsprüfung in GitHub Actions ist für Android- und iOS-Vorschau-Builds wiederhergestellt',
        ],
      },
    ],
  },
  {
    version: '4.5.1',
    date: '2026-07-24',
    title: 'Grundlage für Lokalisierung und Währungen',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Sprachkataloge werden im Web jetzt automatisch erkannt und mit der mobilen Anwendung synchronisiert, sodass weitere Sprachen gezielt als Übersetzungsaufgabe ergänzt werden können',
          'Bereitstellungen können USD, EUR, JPY, GBP, CNY, CHF, AUD, CAD, HKD, SGD, INR, KRW, SEK, NZD oder MXN für einheitliche Währungsformatierung und -prüfung auswählen',
        ],
      },
      {
        heading: 'Zuverlässigkeit und Bedienung',
        items: [
          'Abrechnungen geteilter Rechnungen und Cashflow-Prognosen berücksichtigen jetzt die konfigurierte Währungspräzision, einschließlich ganzer JPY- und KRW-Beträge',
          'Die kompakte Einstellungsseite und das separate Administrationsfenster stellen das vertraute Web-Layout wieder her',
          'Android-Vorschau-Builds verwenden Versionscode 6, damit sie auf vorhandenen Testgeräten als Updates installiert werden können',
        ],
      },
    ],
  },
  {
    version: '4.4.1',
    date: '2026-07-19',
    title: 'Abhängigkeits- und Toolchain-Wartung',
    sections: [
      {
        heading: 'Verbesserungen',
        items: [
          'Die Laufzeit-, Navigations-, Formular-, Symbol-, Lokalisierungs- und Build-Pakete von Expo SDK 57 entsprechen jetzt den validierten Versionen für interne iOS- und Android-Builds',
          'Compiler-, Lint-, Symbol- und Lokalisierungsabhängigkeiten der Webanwendung wurden aktualisiert und GitHub Actions verwendet jetzt die aktuelle Node-Einrichtungsaktion',
        ],
      },
      {
        heading: 'Backend-Zuverlässigkeit',
        items: [
          'Die Resend- und Stripe-SDKs wurden für zusätzliche API-Funktionen, korrigierte Antwort- und Fehlerbehandlung sowie eine geringere Startlatenz des Stripe-Clients aktualisiert',
          'Die Abhängigkeitsprüfungen fanden keine bekannten Schwachstellen; für diese Wartungsversion ist keine Datenbank- oder API-Migration erforderlich',
        ],
      },
    ],
  },
  {
    version: '4.4.0',
    date: '2026-07-16',
    title: 'Sicheres Löschen und zuverlässiges Self-Hosting',
    sections: [
      {
        heading: 'Hinweis für Administratoren',
        items: [
          'Beim ersten Start nach dem Upgrade ersetzt die PostgreSQL-Migration 20260716_01 drei Fremdschlüssel und kann Schreibzugriffe kurz blockieren, während vorhandene Zeilen geprüft werden; verwenden Sie ein reguläres Wartungsfenster und starten Sie bei mehreren Replikaten zunächst nur eine Anwendungsinstanz',
          'Es sind weder manuelle SQL-Befehle noch eine Datenkonvertierung erforderlich; die Migration gleicht das Löschen von Rechnungsfreigaben, Kategoriebudgets und registrierten Geräten an das von BillManager vorgesehene Schema an',
        ],
      },
      {
        heading: 'Sicherheit und Datenintegrität',
        items: [
          'Das vollständige Löschen eines Kontos umfasst jetzt verschachtelte verwaltete Nutzer und deren Rechnungsgruppen, beendet aktive Stripe-Abonnements zuerst und bewahrt lokale Daten, wenn Stripe die Kündigung nicht bestätigen kann',
          'Beim Löschen von Nutzern, Rechnungen und Rechnungsgruppen werden abhängige Authentifizierungs-, Freigabe-, Eigentums- und Prüfdatensätze bereinigt, ohne weiter abrechenbare Abonnements oder Fremdschlüsselfehler zu hinterlassen',
        ],
      },
      {
        heading: 'Verbesserungen für Self-Hosting',
        items: [
          'Archivierte Rechnungen sind wieder erreichbar, der Zugriff auf geteilte Rechnungen funktioniert außerhalb des SaaS-Modus und die Erinnerungsleiste ist vollständig übersetzt',
          'Die vollständige Backend-Testsuite läuft jetzt unabhängig im Self-Hosted- und SaaS-Modus, um installationsspezifische Regressionen zu erkennen',
        ],
      },
    ],
  },
  {
    version: '4.3.3',
    date: '2026-07-15',
    title: 'BillManager Mobile Alpha-1',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'BillManager Mobile ist jetzt als 1.0.0-alpha.1 (Alpha-1) für interne iOS- und Android-Tests markiert – mit nativer Navigation, verschlüsselten Offline-Daten, lokalen Erinnerungen, Biometrie, Passkeys und Widgets',
        ],
      },
      {
        heading: 'Verbesserungen',
        items: [
          'Mobile Einstellungen und Versionsdetails zeigen den Alpha-1-Meilenstein an, während generierte native Builds die store-kompatible Version 1.0.0 beibehalten',
        ],
      },
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Einmalige Rechnungen enden jetzt nach ihrem geplanten Auftreten in mobilen Erinnerungen, Kalender, Analysen und der optimistischen Zahlungsbehandlung',
          'Einladungen zu geteilten Rechnungen zeigen jetzt die kanonischen Angaben zu Eigentümer und Empfänger an und bleiben zu älteren Servern kompatibel',
        ],
      },
    ],
  },
  {
    version: '4.3.2',
    date: '2026-07-15',
    title: 'Sicherheits- und Datenintegritätsabdeckung',
    sections: [
      {
        heading: 'Sicherheit',
        items: [
          'Neue Regressionstests stellen sicher, dass Rechnungsverschiebungen, Budgetänderungen und Zahlungsänderungen keine Rechnungsgruppen-Grenzen überschreiten können',
        ],
      },
      {
        heading: 'Datenintegrität',
        items: [
          'Neue Regressionstests für die Offline-Synchronisierung weisen gruppenübergreifende Änderungen zurück und bewahren neuere Serverdaten bei veralteten Clients',
        ],
      },
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Die v2-Verwaltung von Rechnungsgruppen wurde angeglichen, einschließlich der Zugriffsauflistung vor dem Löschen und Kontozugriffskontrollen',
        ],
      },
    ],
  },
  {
    version: '4.3.1',
    date: '2026-07-15',
    title: 'Einheitliche Einstellungen und Lokalisierungsfehlerbehebungen',
    sections: [
      {
        heading: 'Verbesserungen',
        items: [
          'Kontoeinstellungen und Verwaltung befinden sich jetzt in einem gemeinsamen ganzseitigen Arbeitsbereich; reguläre Nutzer sehen die Einstellungen, während Administratoren zusätzlich auf die Tabs Nutzer und Rechnungsgruppen zugreifen können',
        ],
      },
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Bei der Auswahl von Englisch wird jetzt USD und bei der Auswahl von Deutsch EUR verwendet, auch wenn eine gespeicherte Spracheinstellung nach dem Neuladen wiederhergestellt wird',
          'Beim Löschen einer Rechnungsgruppe können die betroffenen Nutzer vor der Bestätigung wieder über den v2-Datenbankzugriffs-Endpunkt aufgelistet werden',
        ],
      },
    ],
  },
  {
    version: '4.3.0',
    date: '2026-07-10',
    title: 'Internationalisierung und Flexibilität für Self-Hosting',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Wählen Sie in den Einstellungen Englisch oder Deutsch; Oberflächentexte, Datumsangaben, Exporte und Druckausgaben folgen der gewählten Sprache',
          'Selbst gehostete Installationen können DEFAULT_CURRENCY und DEFAULT_LOCALE setzen, um Beträge für ihre Region zu formatieren',
        ],
      },
      {
        heading: 'Verbesserungen',
        items: [
          'Erinnerungen befinden sich jetzt unten rechts und werden ausgeblendet, solange ihre Seitenschublade geöffnet ist',
          'Web- und Mobile-Bibliotheken, Python-Werkzeuge sowie die unterstützten Node.js- und PostgreSQL-Laufzeiten wurden aktualisiert',
        ],
      },
    ],
  },
  {
    version: '4.2.2',
    date: '2026-07-08',
    title: 'Analyse-Arbeitsbereich und Leistungsupdate',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Analysebereiche können jetzt eingeklappt und neu angeordnet werden; das Layout wird pro Nutzer gespeichert',
          'Die Cashflow-Prognose befindet sich jetzt zusammen mit den anderen Planungsansichten im Analysebereich',
          'Erinnerungen erscheinen jetzt als schwebendes Glockensymbol und werden in einer Seitenschublade geöffnet',
        ],
      },
      {
        heading: 'Verbesserungen',
        items: [
          'Kategorieausgaben werden jetzt als gestapelte Balken- und Flächendiagramme statt als Budgetkarten dargestellt',
          'Das Web-Bundle ist nach Routen, Modalfenstern und Anbieterbereichen aufgeteilt, um die Warnung zu großen Bundles zu beseitigen und das anfängliche App-Bundle zu verkleinern',
          'Mantine, Recharts, Python-Abhängigkeiten, PostgreSQL-Standards und die Python-Produktionslaufzeit wurden aktualisiert',
        ],
      },
    ],
  },
  {
    version: '4.2.1',
    date: '2026-07-08',
    title: 'Bessere Lesbarkeit von Erinnerungen im Dunkelmodus',
    sections: [
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Erinnerungskarten verwenden jetzt designsensitive Flächen, damit Rechnungsnamen im Dunkelmodus lesbar bleiben',
          'Karten für überfällige Rechnungen verwenden dieselbe für den Dunkelmodus geeignete Darstellung',
        ],
      },
    ],
  },
  {
    version: '4.2.0',
    date: '2026-07-08',
    title: 'Anbieterneutraler E-Mail-Versand',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Selbst gehostete Installationen können Nachrichten zu Passwortzurücksetzung, Bestätigung, Einladungen, geteilten Rechnungen und E-Mail-OTP per SMTP senden',
          'Der E-Mail-Versand kann jetzt mit EMAIL_PROVIDER=smtp, resend oder none ausgewählt werden',
          'Die SMTP-Konfiguration unterstützt Host, Port, STARTTLS, SSL, optionale Authentifizierung, Zeitüberschreitung, Absender und App-URL',
        ],
      },
      {
        heading: 'Verbesserungen',
        items: [
          'Bestehende Resend-Konfigurationen funktionieren für gehostete und vorhandene Bereitstellungen weiterhin',
          'Admin-Oberfläche, Docker Compose, Umgebungsbeispiele und README beschreiben jetzt den allgemeinen E-Mail-Versand statt nur Resend',
          'Die Dokumentation für selbst gehostete Installationen stellt klar, dass BillManager keinen produktionsreifen SMTP-Server mitliefert und ein E-Mail-Anbieter oder vorhandenes Relay verwendet werden sollte',
        ],
      },
    ],
  },
  {
    version: '4.1.1',
    date: '2026-07-08',
    title: 'Selbst gehostete OIDC-Anbieter',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Generische OIDC-Anmeldung für selbst gehostete Anbieter wie Authelia, Authentik, Keycloak und andere OpenID-Connect-Identitätsanbieter',
          'Konfigurierbare Client-Authentifizierung am Token-Endpunkt mit client_secret_post, client_secret_basic, none oder auto',
          'Konfigurierbare Zuordnung von OIDC-Claims für E-Mail-Adresse, Benutzername und Anzeigename',
        ],
      },
      {
        heading: 'Sicherheit',
        items: [
          'Der OIDC-Autorisierungscode-Ablauf verwendet PKCE, Nonce-Validierung, signierten State, JWKS-ID-Token-Prüfung und Schutz vor State-Wiederverwendung',
          'Die Anmeldung mit verknüpften Konten ordnet bestehende Nutzer sicher anhand des Anbieter-Subjekts oder einer bestätigten E-Mail-Adresse zu',
          'Für vertrauenswürdige selbst gehostete Anbieter ohne email_verified-Claim kann die E-Mail-Bestätigung optional übersprungen werden',
        ],
      },
    ],
  },
  {
    version: '4.1.0',
    date: '2026-06-08',
    title: 'Planung, Budgets und Abrechnungen geteilter Rechnungen',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Kategoriebudgets mit monatlichen Limits, Fortschrittsanzeige und Hinweisen bei Budgetüberschreitung im Analysebereich',
          'Cashflow-Prognose mit Startguthaben, Zeiträumen von 30, 60 oder 90 Tagen, prognostizierten Salden und anstehenden Geldbewegungen',
          'Abrechnungsseite für geteilte Rechnungen mit Forderungen, Verbindlichkeiten, Nettosalden pro Person und zuletzt beglichenen Anteilen',
          'Erinnerungseinstellungen pro Rechnung für anstehende, heute fällige, eingehende und überfällige Zahlungen',
        ],
      },
      {
        heading: 'Verbesserungen',
        items: [
          'Rechnungen unterstützen jetzt Kategorien und Notizen beim Erstellen, Bearbeiten, Filtern, Exportieren und Synchronisieren',
          'Verbindlichkeiten aus geteilten Rechnungen fließen in Cashflow-Prognosen ein, damit anteilige Ausgaben vor der Zahlung sichtbar sind',
          'Erinnerungen im Dashboard berücksichtigen jetzt die für jede Rechnung festgelegten Zeitfenster',
        ],
      },
    ],
  },
  {
    version: '4.0.2',
    date: '2026-03-30',
    title: 'Sicherheitshärtung und stabile Veröffentlichungen',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Social Login (OIDC) – Anmeldung mit Google, Apple, Microsoft oder einem beliebigen OIDC-Anbieter',
          'Microsoft-Anmeldung mit mandantenübergreifender Azure-AD-Unterstützung',
          'Generische OIDC-/SSO-Integration für selbst gehostete Bereitstellungen wie Keycloak, Authentik oder Okta',
          'Konfigurierbare Claim-Zuordnung für benutzerdefinierte OIDC-Anbieter',
          'Zwei-Faktor-Authentifizierung mit E-Mail-OTP und Passkey-Unterstützung (WebAuthn)',
          'Wiederherstellungscodes als 2FA-Ausweichmöglichkeit',
          'Verwaltung verknüpfter Konten zum Verbinden und Trennen von OAuth-Anbietern',
          'Sicherheitseinstellungen zur Verwaltung von 2FA und Passkeys',
        ],
      },
      {
        heading: 'Sicherheit',
        items: [
          'Prüfung der ID-Token-Signatur für unterstützte Social-Login-Anbieter',
          'Kryptografisch sichere OTP-Erzeugung',
          'Schutz vor Wiederverwendung von OAuth-State-Tokens',
          'Brute-Force-Schutz bei der 2FA-Verifizierung',
          'Normalisierung von E-Mail-Adressen für eine konsistente Kontoverknüpfung',
        ],
      },
    ],
  },
  {
    version: '3.8.1',
    date: '2026-02-09',
    title: 'Überarbeitetes Dashboard und neue Analysen',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Neues Dashboard mit Statistik-Karten, anstehenden Rechnungen und letzten Zahlungen',
          'Neue Kalenderseite mit Mehrmonatsansicht und Markierungen für Fälligkeitstermine',
          'Neue Analyseseite mit Ausgabentrends, Kontoaufschlüsselung, Jahresvergleich und Jahresübersicht',
          'Anklickbare Statistik-Karten im Dashboard öffnen die entsprechend gefilterte Rechnungsansicht',
          'Ein Filterhinweis auf der Rechnungsseite zeigt aktive Filter mit einer Schaltfläche zum Zurücksetzen',
          'Der Zahlungsverlauf ist jetzt ein eigener Eintrag in der Seitennavigation',
        ],
      },
      {
        heading: 'Verbesserungen',
        items: [
          'Ein Klick auf den Seitenleistenkalender öffnet die nach dem gewählten Datum gefilterte Rechnungsseite',
          'Filter für anstehende Rechnungen in der Seitenleiste öffnen die Rechnungsseite',
          'Die Seite „Alle Zahlungen“ verwendet standardmäßig die letzten 30 Tage',
          'Die Statistik-Karte für die Monatssumme zeigt bezahlte und verbleibende Beträge',
          'Karten der Jahresübersicht zeigen beschriftete Summen für Ausgaben, Einzahlungen und Netto',
          'Versions- und Lizenzangaben sind am unteren Rand der Seitenleiste fixiert',
          'Der Hilfe-Link ist auf jeder Seite in der Fußzeile der Seitenleiste sichtbar',
        ],
      },
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Das Bearbeiten von Zahlungen auf der Seite „Alle Zahlungen“ speichert Änderungen jetzt korrekt',
          'Nach dem Löschen von Zahlungen auf der Seite „Alle Zahlungen“ wird die Liste jetzt aktualisiert',
          'Der zu helle Hintergrund der Jahresübersicht im Dunkelmodus wurde korrigiert',
          'Abgeschnittener Text der Schaltfläche „Heute“ auf der Kalenderseite wurde korrigiert',
        ],
      },
    ],
  },
  {
    version: '3.7.0',
    date: '2026-01-19',
    title: 'Ansicht für alle Rechnungsgruppen',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Alle Rechnungsgruppen in einer Ansicht anzeigen und verwalten',
          'Beim Anzeigen aller Rechnungsgruppen können neue Rechnungen einer Gruppe zugewiesen werden',
          'Bestehende Rechnungen können beim Bearbeiten zwischen Gruppen verschoben werden',
          'Monatsstatistiken werden über alle zugänglichen Datenbanken zusammengefasst',
          'Die mobile App unterstützt die Ansicht aller Rechnungsgruppen einschließlich Gruppenauswahl vollständig',
        ],
      },
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Im Dialog zum Bearbeiten von Nutzern werden Rechnungsgruppen jetzt korrekt vorausgewählt',
          'Die Datenbankauswahl wird unmittelbar nach einer Änderung der Nutzerberechtigungen aktualisiert',
        ],
      },
    ],
  },
  {
    version: '3.6.1',
    date: '2026-01-15',
    title: 'Sicherheitshärtung',
    sections: [
      {
        heading: 'Sicherheit',
        items: [
          'Die Offenlegung von Ausnahmeinformationen in API-Antworten wurde verhindert',
          'Abhängigkeiten wurden zur Behebung von Sicherheitslücken aktualisiert',
          'Die Eingabevalidierung an API-Endpunkten wurde verbessert',
        ],
      },
      {
        heading: 'Fehlerbehebungen',
        items: [
          'Probleme mit der Testdatenbank-Konfiguration in CI wurden behoben',
          'TypeScript-Fehler im API-Client wurden behoben',
        ],
      },
    ],
  },
  {
    version: '3.6.0',
    date: '2026-01-10',
    title: 'Geteilte Rechnungen',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Rechnungen für geteilte Ausgaben mit anderen Nutzern teilen',
          'Aufteilung nach Prozentsatz, festem Betrag oder zu gleichen Teilen konfigurieren',
          'Nachverfolgen, wann Beteiligte ihren Anteil als bezahlt markieren',
          'Zahlungen von Beteiligten erscheinen als Einnahmen in den Trends',
          'Ausstehende Einladungen zu geteilten Rechnungen können angenommen oder abgelehnt werden',
        ],
      },
      {
        heading: 'Verbesserungen',
        items: [
          'Erweiterter Zahlungsverlauf mit Markierungen für geteilte Zahlungen',
          'Neuer Bereich für geteilte Rechnungen in der mobilen App',
        ],
      },
    ],
  },
  {
    version: '3.5.0',
    date: '2025-12-20',
    title: 'Mobile App und Push-Benachrichtigungen',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Native mobile App für Android; iOS folgt in Kürze',
          'Push-Benachrichtigungen für Rechnungserinnerungen',
          'Offline-Synchronisierung mit Konfliktauflösung',
          'Geräteverwaltung in den Kontoeinstellungen',
        ],
      },
      {
        heading: 'API',
        items: [
          'Neue JWT-basierte API v2 für mobile Apps',
          'Delta-Synchronisierungsendpunkt für effiziente Datenübertragung',
          'Geräteregistrierung für Push-Benachrichtigungen',
        ],
      },
    ],
  },
  {
    version: '3.4.0',
    date: '2025-12-01',
    title: 'Nutzereinladungen',
    sections: [
      {
        heading: 'Neue Funktionen',
        items: [
          'Nutzereinladungen per E-Mail',
          'Nutzer mit vorkonfiguriertem Zugriff auf Rechnungsgruppen einladen',
          'Eingeladene Nutzer legen bei der ersten Anmeldung ein eigenes Passwort fest',
          'Ausstehende Einladungen im Admin-Bereich verwalten',
        ],
      },
    ],
  },
];

export default germanReleaseNotes;
