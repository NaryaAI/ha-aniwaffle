# Aniwaffle for Home Assistant

Text-to-speech with the anime-style voices of [Aniwaffle](https://aniwaffle.com). Use it for announcements in automations and for the replies of your voice assistant.

It speaks English and Japanese. Every voice speaks both and follows the language of the text.

You need Home Assistant 2026.10.4 or later and an [Aniwaffle API key](https://aniwaffle.com/app/keys).

## Install

**Home Assistant 2026.11 or later:**

1. Open **Settings** › **Marketplace**. The first time, it asks you to accept a notice about community projects.
2. Search for `Aniwaffle`. If it is not in the catalog, select **Add from link** and enter `https://github.com/NaryaAI/ha-aniwaffle`. Repositories added this way need a GitHub account: the Marketplace shows a code that you confirm on GitHub.
3. Open **Aniwaffle** and select **Install**. The setup opens right after it.

**Home Assistant 2026.10, with [HACS](https://hacs.xyz) already installed:**

1. In HACS, open the menu, select **Custom repositories**, and add `https://github.com/NaryaAI/ha-aniwaffle` with the type **Integration**.
2. Open **Aniwaffle**, select **Download**, and restart Home Assistant.

**By hand:** copy `custom_components/aniwaffle` into the `custom_components` folder of your configuration and restart.

## Set up

1. Open **Settings** › **Devices & services** › **Add integration** and choose **Aniwaffle**.
2. Paste your API key.
3. Choose a voice and a model.

To change the voice or the model later, select the gear on the page of the integration. The list has the built-in voices and the voices of your own workspace. To change the key, select **Reconfigure** in the menu next to the gear.

## Use

**Try it:** open **Media** › **Text-to-speech** › **Aniwaffle**, enter a message and select **Say**.

**In an automation:**

```yaml
action: tts.speak
target:
  entity_id: tts.aniwaffle
data:
  media_player_entity_id: media_player.living_room
  message: The bath is ready.
```

In Japanese it is the same, only the message changes: `message: お風呂が沸いたよ。` You do not need `language`, whatever the language of your Home Assistant is. If you set it, only `en` and `ja` are accepted. If you rename the entity, change `tts.aniwaffle` in your automations too.

To use another voice or model for one message, add its name or ID:

```yaml
  options:
    voice: Miharu
    model: Waffle Mono 0.1 Preview
```

**In a voice assistant:** open **Settings** › **Voice assistants**, select your assistant and choose **Aniwaffle** under **Text-to-speech**. The assistant keeps the voice you choose there, also when you change the voice of the integration later. Home Assistant offers Aniwaffle only to assistants whose language is English or Japanese, so if yours uses another language, add an assistant in one of these two.

**Emotions and sounds:** write tags into the message, for example `<happy>Welcome home!</happy>` or `[laughing]`. See [emotion and sound tags](https://aniwaffle.com/docs/emotion-tags). Close every tag you open, the last one first. You can put one delivery inside one emotion, `<happy><whispering>Guess what!</whispering></happy>`, but not two emotions inside each other. With the Stereo model, a position goes around both.

**Brackets:** `[`, `<` and `\` that do not belong to a tag are spoken as text, for example `Press [enter]`. To speak the name of a tag itself, put a backslash before it: `\[laughing]`. In YAML, use single quotes then: `message: 'He wrote \[laughing].'`

**Replies of language models:** thinking in `<think>` at the start of a reply is not spoken. A simple Markdown link, `[our page](https://example.org)`, is spoken without its address. Other links may send their address too.

## Good to know

- Only `aniwaffle.com` is contacted. It gets the message, your API key, the voice, the model and the audio format, and the name and version of this integration. No other data of your home is sent.
- Home Assistant keeps the API key in readable form in its configuration folder, like the keys of other integrations. Protect that folder and its backups. When a message cannot be spoken, its beginning can appear in the log.
- New speech made by Aniwaffle uses credits of your API key. Speech that Home Assistant still has in its cache, and speech of other engines, does not. The cache depends on the settings of Home Assistant and of the action, and on the message, the voice and the model being the same.
- After a lost answer, Aniwaffle can reuse the same request for up to 23 hours. The integration remembers up to 100 unresolved requests until reload or restart. A repeat can cost credits again if the request was forgotten, the text, voice or model changes, or another stream asks for the same speech while it is running. After a "may already have been charged" warning, repeating the line starts a new request.
- A long message is sent in parts of at most 500 characters, cut at the end of a sentence. A single sentence that is longer is cut at a pause, a space or, without any, inside a word. If a later part is refused, lost or cancelled, the earlier ones have been charged, and repeating the message can charge them again.
- Changing the settings or removing the integration cancels speech that is not finished. Audio that a player already has can go on.
- New voices of your workspace appear after you select **Reload** in the menu of the integration.
- Check the license of a voice before you publish or sell audio made with it.

## When it does not speak

Look in **Settings** first. A refused key, missing credits or a deleted voice show up there with the reason. For everything else, the reason is in **Settings** › **System** › **Logs**, in the line that starts with "Error getting audio".

| Reason | What to do |
| --- | --- |
| "Check the tag" or "tags are open" | Correct the [tags](https://aniwaffle.com/docs/emotion-tags) in the message. |
| "does not match any voice" | Choose another voice, or correct its name. |
| "Could not reach Aniwaffle" | Check the internet connection of Home Assistant. |
| "did not answer within" | Try again later. A part of a message is given up after 120 seconds. |
| "may already have been charged" | The first result cannot be fetched any more. Repeating the message makes new speech, which is charged. |

## Remove

Open the page of the integration, select **Delete** in the menu. Then uninstall it in the Marketplace or in HACS, or delete the folder you copied, and restart Home Assistant.

## Development

```shell
pip install "pytest-homeassistant[bluetooth]" mutagen ha-ffmpeg sentence-stream==1.3.0 ruff
ruff check . && ruff format --check .
pytest
```
