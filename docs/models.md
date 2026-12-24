# Models, settings and keys
[Back to the README](../README.md)

## Set it up
![The setup menu, opened inside a chat with /configure](../assets/configure.png)

`dalal configure`, or `/configure` in a chat, opens a menu:

- **Model and provider:** choose a service, enter its key, and pick a model from its list. Each one
  you set up is saved under a name, so you can switch between them.
- **Switch to a saved model,** or forget one. In a chat, `/model` does the same.
- **Add an MCP server,** and once you have one, turn servers on or off or remove them.
- **Chat settings:** the permission mode and the colours.
- **About you** and **Browser,** see [About you](profile.md) and [Search and browser](browser.md).

Run it again at any time. Your current values are filled in, so Enter keeps them, and Esc leaves a
step without saving it. Before it saves a model it can send a short test message, which costs a few
tokens and shows whether the key, the address and tool use all work.

In a chat, changes work from your next message and the conversation goes on. After a change of
service, key or MCP servers the model no longer has its private reasoning from before, but it still
sees everything that was said. If a project's own settings win over yours, `/configure` says so.

## Models
These can be chosen by name: Anthropic, OpenAI, Azure, Amazon Bedrock, Google Gemini, OpenRouter,
Mistral, DeepSeek, xAI, Groq, Together AI, Hugging Face, Ollama and LM Studio. "Another server" takes
the address of any other OpenAI-compatible one. If a service's usual key variable is set, such as
`GEMINI_API_KEY` or `OPENROUTER_API_KEY`, setup uses it.

In the config file they come down to four providers:

| Provider | Models | Key variable |
| --- | --- | --- |
| `anthropic` | Claude | `ANTHROPIC_API_KEY` |
| `openai_compat` | OpenAI and all compatible servers | `OPENAI_API_KEY` (OpenAI only) |
| `azure` | GPT, Claude, DeepSeek, Grok, Llama, Mistral and others you have deployed | `AZURE_OPENAI_API_KEY` |
| `bedrock` | Claude, Nova, Llama, Mistral, GPT and other chat models on AWS | `AWS_BEARER_TOKEN_BEDROCK` |

**Azure** covers Azure OpenAI, Azure AI Foundry and Azure AI (Cognitive) Services. `model` is the
name of your deployment, and `api` is the kind of model behind it:

```yaml
provider: azure
base_url: https://my-resource.services.ai.azure.com   # any address the portal shows
api: responses        # GPT. For Claude: messages. For all others: chat
model: my-deployment
```

Claude needs the `services.ai.azure.com` address. Sign-in is by key only, not Entra ID.

**Bedrock** takes a Bedrock API key, which you create in the AWS console:

```yaml
provider: bedrock
base_url: https://bedrock-runtime.us-east-1.amazonaws.com   # your region
model: global.anthropic.claude-opus-5-6                     # /model lists what is available
```

To use an AWS profile, SSO or role instead of a key, install with
`uv tool install --force --editable . --with "openai[bedrock]"`. The packaged program supports only
the key.

The model has to be able to use tools. Models for images, speech or embeddings do not work here.

## Where your API keys are kept
Dalal looks in this order: the environment (the variables below, or the one named by `api_key_env`),
then where it saved the key you typed.

- **Windows, macOS and Linux with a desktop:** in the system's keyring, encrypted.
- **Linux without a keyring** (WSL, servers, containers): Dalal asks once whether to save the key in
  `~/.config/dalal/secrets.yaml`. Only your account can read that file, but it is **not encrypted**,
  so do not share or commit it. If you say no, the key is forgotten when you leave Dalal.

To use the file even where there is a keyring, add `key_storage: file` to your own `config.yaml`.
To remove a key from the file, delete its line.

The agent's file tools refuse to open `secrets.yaml`, and known keys are hidden from what the agent
sees. Commands it runs do not get your keys as variables, but a command can read any file that you
can, so look at a command before you allow it.

To keep keys encrypted on Linux without a desktop, install a keyring instead (`sudo apt install
--no-install-recommends gnome-keyring`) and enter the key again. Dalal then asks for the keyring's
password once after each restart.
