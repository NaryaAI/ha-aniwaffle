# Aniwaffle for Home Assistant

Text-to-speech with the anime-style voices of [Aniwaffle](https://aniwaffle.com). Use it for announcements in automations and for the replies of your voice assistant.

It speaks English and Japanese. Every voice speaks both and follows the language of the text.

You need Home Assistant 2026.10.4 or later and an [Aniwaffle API key](https://aniwaffle.com/app/keys).

## Install

1. In Home Assistant, open **Settings** › **Marketplace**. On versions before 2026.11, open **HACS**.
2. Add `https://github.com/NaryaAI/ha-aniwaffle` as a custom repository of the type **Integration**. You can skip this step when a search for `Aniwaffle` already finds it.
3. Open **Aniwaffle** and select **Install** (**Download** in HACS).
4. Restart Home Assistant if it asks you to.

To install by hand, copy `custom_components/aniwaffle` into the `custom_components` folder of your configuration and restart.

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

To use another voice or model for one message, add its name or ID:

```yaml
  options:
    voice: Miharu
    model: Waffle Mono 0.1 Preview
```

**In a voice assistant:** open **Settings** › **Voice assistants**, select your assistant and choose **Aniwaffle** under **Text-to-speech**. The assistant keeps the voice you choose there, also when you change the voice of the integration later. Home Assistant offers Aniwaffle only to assistants whose language is English or Japanese, so if yours uses another language, add an assistant in one of these two.

**Emotions and sounds:** write tags into the message, for example `<happy>Welcome home!</happy>` or `[laughing]`. See [emotion and sound tags](https://aniwaffle.com/docs/emotion-tags). Close every tag you open, and open at most 8 at the same time.

**Brackets:** `[`, `<` and `\` that do not belong to a tag are spoken as text, for example `Press [enter]`. To speak the name of a tag itself, put a backslash before it: `\[laughing]`. In YAML, use single quotes then: `message: 'He wrote \[laughing].'`

**Replies of language models:** thinking in `<think>` at the start of a reply is not spoken. A Markdown link is spoken without its address.

## Good to know

- The message is sent to `aniwaffle.com` to be spoken, together with the name and version of this integration. No other data of your home is sent, and no other host is used.
- Home Assistant keeps the API key in readable form in its configuration folder, like the keys of other integrations. Protect that folder and its backups. When a message cannot be spoken, the beginning of the message appears in the log.
- Every new message uses credits of your API key. Home Assistant plays an announcement again without a new request while it is in its cache. That depends on the cache settings of Home Assistant and of the action, and on the voice and model being the same.
- Long messages are sent in parts of at most 500 characters, cut at the end of a sentence. A single sentence that is longer is cut at a pause, a space or, without any, inside a word.
- Changing or removing the integration stops what it is saying.
- New voices of your workspace appear after you select **Reload** in the menu of the integration.
- Check the license of a voice before you publish or sell audio made with it.

## When it does not speak

Look in **Settings** first. A refused key, missing credits or a deleted voice show up there with the reason. For everything else, the reason is in **Settings** › **System** › **Logs**, in the line that starts with "Error getting audio".

| Reason | What to do |
| --- | --- |
| "is never closed" or "tags are open" | Correct the [tags](https://aniwaffle.com/docs/emotion-tags) in the message. |
| "does not match any voice" | Choose another voice, or correct its name. |
| "Could not reach Aniwaffle" | Check the internet connection of Home Assistant. |
| "did not answer within" | Try again later. A part of a message is given up after 120 seconds. |

## Remove

Open the page of the integration, select **Delete** in the menu, then remove it in the Marketplace.

## Development

```shell
pip install "pytest-homeassistant[bluetooth]" mutagen ha-ffmpeg sentence-stream==1.3.0 ruff
ruff check . && ruff format --check .
pytest
```
