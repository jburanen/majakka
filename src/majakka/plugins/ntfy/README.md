# ntfy

Sends Majakka's notifications as push messages to phones and desktops, through [ntfy.sh](https://ntfy.sh) or an ntfy
server of your own. Majakka decides who gets which notification: by the rules on **Settings › Notifications**, and by
what each user chooses in their own settings under **Notifications**. This plugin only delivers them.

## What you need

- The ntfy app, or its web page, with a subscription to a topic.
- A topic that nobody can guess, if the server is public: anyone who knows a topic on ntfy.sh can read it. For
  anything confidential, use your own server with access control.

## Settings

Under **Plugins › ntfy › Settings**:

| Setting | What it is |
|---|---|
| Server | `https://ntfy.sh`, or the address of your own server. It must be https |
| Access token | Only for a server or topic that needs a login. Kept encrypted. It must be allowed to write to the topics |
| Trusted certificate | For a server with a self-signed certificate: paste it, or press **Fetch** and compare the fingerprint with the server's own. Then only exactly that certificate is accepted. After the server gets a new one, press **Update** |

Then send a test to your topic on **Settings › Notifications**.

## The messages

The title and text of the notification, and a tap opens it in Majakka. Warnings have priority 4 (high) and critical
ones 5 (max), which ntfy can let through "do not disturb"; the others have the default, 3. Text over about 3900 bytes
is cut off.

## What it keeps

Only its settings. It opens no connection itself: Majakka's HTTPS transport does.
