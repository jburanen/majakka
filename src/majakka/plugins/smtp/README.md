# Email (SMTP)

Sends Majakka's notifications by email, through your SMTP server. Majakka decides who gets which
notification: by the rules on **Settings › Notifications**, and by what each user chooses in their own
settings under **Notifications**. This plugin only delivers them.

## What you need

- An SMTP server that takes mail from Majakka: your mail server, a relay on the local network, or a
  service such as your provider's.
- An address for Majakka to send from, which that server allows.
- For users: an email address in their profile, at a domain that **Settings › Organization** allows.

## Settings

Under **Plugins › Email (SMTP) › Settings**:

| Setting | What it is |
|---|---|
| Server | The name or address of the SMTP server |
| Encryption | **STARTTLS** (usually port 587), **TLS** (usually 465) or **None**, only for a relay on the local network (usually 25). The server's certificate must be one that the system trusts, or the trusted certificate below |
| Trusted certificate | For a mail server with a self-signed certificate: paste it, or the certificate of the authority that signed it, in PEM. Or press **Fetch** and compare the fingerprint with the server's own; after the server gets a new one, press **Update**. Majakka then trusts only that certificate and does not check the server's name |
| Port | Empty for the usual port of the encryption |
| Username, Password | Empty if the server takes mail from Majakka without a login. The password is kept encrypted, and only ever sent encrypted |
| From address, From name | Who the notifications come from |

Then send a test on **Settings › Notifications**.

## The emails

The subject is the notification's title, with "Warning: " or "Critical: " in front for those. The body has
what happened and a link to it in Majakka. Recipients are only in the envelope: none of them sees who else
got it. Each email says that it was sent automatically (`Auto-Submitted`), so that nobody's mail answers it.

## What it keeps

Only its settings. It keeps no email once it is sent, and opens no connection itself: Majakka's SMTP
transport does.
