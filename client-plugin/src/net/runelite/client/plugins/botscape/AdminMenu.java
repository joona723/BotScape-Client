package net.runelite.client.plugins.botscape;

import java.awt.BorderLayout;
import java.awt.CardLayout;
import java.awt.Color;
import java.awt.Component;
import java.awt.Dimension;
import java.awt.FlowLayout;
import java.awt.Font;
import java.awt.Point;
import java.awt.Rectangle;
import java.awt.Window;
import java.awt.event.ActionEvent;
import java.awt.event.KeyEvent;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.function.Supplier;
import java.util.prefs.Preferences;
import javax.swing.AbstractAction;
import javax.swing.BorderFactory;
import javax.swing.DefaultListModel;
import javax.swing.JButton;
import javax.swing.JComponent;
import javax.swing.JDialog;
import javax.swing.JLabel;
import javax.swing.JList;
import javax.swing.JOptionPane;
import javax.swing.JPanel;
import javax.swing.JScrollPane;
import javax.swing.JTextField;
import javax.swing.KeyStroke;
import javax.swing.ListCellRenderer;
import javax.swing.ListSelectionModel;
import javax.swing.SwingUtilities;
import javax.swing.event.DocumentEvent;
import javax.swing.event.DocumentListener;
import net.runelite.client.ui.ColorScheme;

/**
 * User-requested: the admin commands as a menu, opened with the § key. The client opens it only when the server says
 * this player is an admin (GET /players/{name}/admin-menu), and the server checks admin again for every command
 * (POST /players/{name}/command runs it as the player playing in this client, never for a bot).
 *
 * User-asked 2026-12-24 ("pretty rough... hard to find anything... search bars"): one search box over everything. Every
 * boss, place, gear set, command and quest is its own row: type a few letters, Enter goes there. The categories are on the
 * left, a star keeps a row in Favourites, and the last things run are in Recent.
 */
class AdminMenu
{
	private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(AdminMenu.class);

	private static final String FAVOURITES = "Favourites";
	private static final String RECENT = "Recent";
	private static final String BOSSES = "Bosses";
	private static final String TELEPORTS = "Teleports";
	private static final String NEW = "New content";
	private static final String GEAR = "Gear & spells";
	private static final String QUESTS = "Quests";
	private static final String COMMANDS = "All commands";
	private static final List<String> CATEGORIES = List.of(FAVOURITES, RECENT, BOSSES, TELEPORTS, NEW, GEAR, QUESTS, COMMANDS);

	/** A command whose picks are rows of their own, and the category they go in. */
	private static final Map<String, String> PICKS = Map.of("boss", BOSSES, "wing", BOSSES, "tp", TELEPORTS, "new", NEW,
		"gear", GEAR, "spellbook", GEAR);

	private static final List<String> COMMAND_GROUPS = List.of("Bosses & raids", "Minigames", "Teleport", "Stats & gear",
		"Items & bank", "Progress", "Debug", "Server");
	private static final List<String> BOSS_GROUPS = List.of("God Wars", "Raids", "Waves & arenas", "Slayer", "Wilderness",
		"Desert Treasure II", "Varlamore", "Other bosses", "Fractured Archive");

	/** The short names ::boss takes, as players know them: {name, group}. One that isn't here shows as it's written. */
	private static final Map<String, String[]> BOSS_NAMES = new LinkedHashMap<>();

	static
	{
		boss("God Wars", "graardor=General Graardor (Bandos)", "kree=Kree'arra (Armadyl)", "zilyana=Commander Zilyana (Saradomin)",
			"kril=K'ril Tsutsaroth (Zamorak)", "nex=Nex");
		boss("Raids", "cox=Chambers of Xeric", "olm=Great Olm (Chambers of Xeric)", "tob=Theatre of Blood",
			"tob entry=Theatre of Blood, entry mode", "tob nylocas=Nylocas (Theatre of Blood)", "tob sotetseg=Sotetseg (Theatre of Blood)",
			"tob xarpus=Xarpus (Theatre of Blood)", "verzik=Verzik Vitur (Theatre of Blood)", "toa=Tombs of Amascut");
		boss("Waves & arenas", "jad=TzTok-Jad", "fight cave=Fight Caves", "inferno=Inferno, wave 1", "inferno jad=Inferno, Jad",
			"triple jad=Inferno, triple Jads", "zuk=TzKal-Zuk", "gauntlet=The Gauntlet", "corrupted gauntlet=Corrupted Gauntlet",
			"barrows=Barrows");
		boss("Slayer", "cerberus=Cerberus", "kraken=Kraken", "thermy=Thermonuclear smoke devil", "sire=Abyssal Sire",
			"hydra=Alchemical Hydra", "grotesque guardians=Grotesque Guardians", "araxxor=Araxxor");
		boss("Wilderness", "chaos elemental=Chaos Elemental", "chaos fanatic=Chaos Fanatic", "crazy archaeologist=Crazy archaeologist",
			"scorpia=Scorpia", "callisto=Callisto", "artio=Artio", "venenatis=Venenatis", "spindel=Spindel", "vetion=Vet'ion",
			"calvarion=Calvar'ion");
		boss("Desert Treasure II", "duke=Duke Sucellus", "vardorvis=Vardorvis", "whisperer=The Whisperer",
			"awakened whisperer=The Whisperer, awakened", "leviathan=The Leviathan");
		boss("Varlamore", "amoxliatl=Amoxliatl", "moons of peril=Moons of Peril", "doom=Doom of Mokhaiotl", "hueycoatl=The Hueycoatl",
			"colosseum=Fortis Colosseum", "sol heredit=Sol Heredit");
		boss("Other bosses", "zulrah=Zulrah", "vorkath=Vorkath", "dks=Dagannoth Kings", "rex=Dagannoth Rex", "prime=Dagannoth Prime",
			"supreme=Dagannoth Supreme", "mole=Giant Mole", "corp=Corporeal Beast", "nightmare=The Nightmare",
			"phosani=Phosani's Nightmare", "muspah=Phantom Muspah", "kbd=King Black Dragon", "kq=Kalphite Queen");
	}

	private static void boss(String group, String... names)
	{
		for (String n : names)
		{
			int i = n.indexOf('=');
			BOSS_NAMES.put(n.substring(0, i), new String[]{n.substring(i + 1), group});
		}
	}

	/** Asked once more before they run: they kick, reboot or throw things away. */
	private static final Set<String> CONFIRM = Set.of("reboot", "slowreboot", "kick", "setmod", "reset", "invclear",
		"bankclear", "clearbank", "wornclear", "announce");

	private static final Color ROW = ColorScheme.DARKER_GRAY_COLOR;
	private static final Color ROW_SELECTED = new Color(0x4a3a1a);
	private static final Color DONE = new Color(0x3ecf6e);
	private static final Color STARTED = new Color(0xe8b64c);
	private static final Color NOT_STARTED = new Color(0xf0716a);
	/** A click this far left on a row is on its star. */
	private static final int STAR_WIDTH = 28;

	/** One line of the list: something to run, or a group's heading ([command] null). */
	static final class Row
	{
		final String category;
		final String group;
		final String title;
		final String detail;
		final String command;
		/** Extra words the search finds it by. */
		final String words;
		boolean takesArgs;
		Map<String, Object> quest;

		Row(String category, String group, String title, String detail, String command, String words)
		{
			this.category = category;
			this.group = group;
			this.title = title;
			this.detail = detail;
			this.command = command;
			this.words = words;
		}

		boolean heading()
		{
			return command == null;
		}
	}

	private static AdminMenu open;
	private static final Preferences PREFS = Preferences.userRoot().node("botscape/admin-menu");
	/** Commands, newest first; both are kept on this PC. */
	private static final List<String> recent = load("recent");
	private static final Set<String> favourites = new LinkedHashSet<>(load("favourites"));
	private static Rectangle place;
	private static String lastCategory = BOSSES;

	private JDialog dialog;
	final JPanel root = new JPanel(new BorderLayout(0, 8));
	private final Supplier<String> player;
	final JTextField search = new JTextField();
	final JList<String> categories = new JList<>(CATEGORIES.toArray(new String[0]));
	private final DefaultListModel<Row> model = new DefaultListModel<>();
	final JList<Row> list = new JList<>(model);
	private final JLabel detail = new JLabel(" ");
	private final JLabel status = new JLabel(" ");
	private final JLabel stepper = new JLabel(" ");
	private final JTextField args = new JTextField(18);
	private final CardLayout actionCards = new CardLayout();
	private final JPanel actions = new JPanel(actionCards);
	private final JButton go = new JButton("Go");
	private List<Row> rows = new ArrayList<>();
	private boolean filling;

	/** Asks the server (off the client thread) and opens the menu only for an admin. */
	static void toggle(Window owner, Supplier<String> player)
	{
		if (open != null && open.dialog != null && open.dialog.isShowing())
		{
			open.close();
			return;
		}
		new Thread(() ->
		{
			Map<String, Object> menu = fetch(player.get());
			if (menu == null || !Boolean.TRUE.equals(menu.get("admin")))
			{
				return;   // not an admin (or offline): no menu at all
			}
			SwingUtilities.invokeLater(() ->
			{
				open = new AdminMenu(player);
				open.show(menu);
				open.openDialog(owner);
			});
		}, "botscape-admin-menu").start();
	}

	@SuppressWarnings("unchecked")
	private static Map<String, Object> fetch(String name)
	{
		if (name == null)
		{
			return null;
		}
		try
		{
			Object answer = Gateway.get("/players/" + Gateway.enc(name) + "/admin-menu");
			return answer instanceof Map ? (Map<String, Object>) answer : null;
		}
		catch (Exception e)
		{
			log.warn("Bot Scape: admin menu failed", e);
			return null;
		}
	}

	AdminMenu(Supplier<String> player)
	{
		this.player = player;
		root.setBorder(BorderFactory.createEmptyBorder(10, 10, 10, 10));
		root.setBackground(ColorScheme.DARK_GRAY_COLOR);
		root.setPreferredSize(new Dimension(720, 560));

		search.putClientProperty("JTextField.placeholderText", "Search bosses, places, gear, quests and commands");
		search.setFont(search.getFont().deriveFont(15f));
		search.setPreferredSize(new Dimension(200, 34));
		onChange(search, () -> refill(true));
		root.add(search, BorderLayout.NORTH);

		categories.setSelectionMode(ListSelectionModel.SINGLE_SELECTION);
		categories.setBackground(ColorScheme.DARKER_GRAY_COLOR);
		categories.setFixedCellHeight(34);
		categories.setFixedCellWidth(150);
		categories.setCellRenderer(this::categoryCell);
		categories.setSelectedValue(lastCategory, false);
		categories.addListSelectionListener(e ->
		{
			if (e.getValueIsAdjusting() || filling || categories.getSelectedValue() == null)
			{
				return;
			}
			lastCategory = categories.getSelectedValue();
			if (!search.getText().isEmpty())
			{
				search.setText("");   // refills
			}
			else
			{
				refill(true);
			}
		});
		categories.addMouseListener(new MouseAdapter()
		{
			@Override
			public void mousePressed(MouseEvent e)
			{
				// During a search the category it was on is still the selected one: a click on it goes back to it.
				if (!search.getText().isEmpty())
				{
					search.setText("");
				}
			}
		});
		JScrollPane left = new JScrollPane(categories);
		left.setBorder(BorderFactory.createLineBorder(ColorScheme.MEDIUM_GRAY_COLOR));
		left.setPreferredSize(new Dimension(152, 100));

		list.setSelectionMode(ListSelectionModel.SINGLE_SELECTION);
		list.setBackground(ROW);
		list.setCellRenderer(this::rowCell);
		list.addListSelectionListener(e ->
		{
			if (!e.getValueIsAdjusting() && !filling)
			{
				picked();
			}
		});
		list.addMouseListener(new MouseAdapter()
		{
			@Override
			public void mouseClicked(MouseEvent e)
			{
				Row row = rowAt(e.getPoint());
				if (row == null || row.heading())
				{
					return;
				}
				if (e.getX() < STAR_WIDTH)
				{
					star(row);
				}
				else if (e.getClickCount() == 2)
				{
					run(row);
				}
			}
		});
		JScrollPane middle = new JScrollPane(list);
		middle.setBorder(BorderFactory.createLineBorder(ColorScheme.MEDIUM_GRAY_COLOR));
		middle.getVerticalScrollBar().setUnitIncrement(24);

		JPanel center = new JPanel(new BorderLayout(8, 0));
		center.setOpaque(false);
		center.add(left, BorderLayout.WEST);
		center.add(middle, BorderLayout.CENTER);
		root.add(center, BorderLayout.CENTER);
		root.add(bottom(), BorderLayout.SOUTH);

		// The arrows move through the list while the cursor stays in the search box; Enter runs, Esc clears, then closes.
		key(search, KeyEvent.VK_DOWN, () -> move(1));
		key(search, KeyEvent.VK_UP, () -> move(-1));
		key(search, KeyEvent.VK_PAGE_DOWN, () -> move(8));
		key(search, KeyEvent.VK_PAGE_UP, () -> move(-8));
		key(search, KeyEvent.VK_ENTER, () -> enter(list.getSelectedValue()));
		key(list, KeyEvent.VK_ENTER, () -> enter(list.getSelectedValue()));
		// The client's own § key only hears the game's canvas: with the menu in front it has to close itself.
		java.awt.event.KeyAdapter section = new java.awt.event.KeyAdapter()
		{
			@Override
			public void keyTyped(KeyEvent e)
			{
				if (e.getKeyChar() == '§')
				{
					e.consume();
					close();
				}
			}
		};
		for (JComponent c : List.of(search, args, list, categories))
		{
			c.addKeyListener(section);
		}
		root.getInputMap(JComponent.WHEN_ANCESTOR_OF_FOCUSED_COMPONENT).put(KeyStroke.getKeyStroke(KeyEvent.VK_ESCAPE, 0), "esc");
		root.getActionMap().put("esc", action(() ->
		{
			if (search.getText().isEmpty())
			{
				close();
			}
			else
			{
				search.setText("");
				search.requestFocusInWindow();
			}
		}));
	}

	private JPanel bottom()
	{
		detail.setForeground(Color.WHITE);
		detail.setVerticalAlignment(JLabel.TOP);
		detail.setPreferredSize(new Dimension(100, 34));

		args.setToolTipText("What the command needs (see its example). Enter runs it.");
		args.putClientProperty("JTextField.placeholderText", "What it needs, see the example");
		args.addActionListener(e -> run(list.getSelectedValue()));
		go.setFocusable(false);
		go.addActionListener(e -> run(list.getSelectedValue()));

		JPanel plain = strip();
		plain.add(go);
		JPanel command = strip();
		command.add(args);
		command.add(button("Run", () -> run(list.getSelectedValue())));
		JPanel quest = strip();
		quest.add(button("Start stepper", () -> quest("quest active ")));
		quest.add(button("Complete", () -> quest("quest complete ")));
		quest.add(button("Reset", () -> quest("quest reset ")));
		quest.add(button("◀ Prev step", () -> send("quest prev")));
		quest.add(button("Next step ▶", () -> send("quest next")));
		quest.add(button("Stepper off", () -> send("quest active off")));
		actions.setOpaque(false);
		actions.add(strip(), "none");
		actions.add(plain, "go");
		actions.add(command, "command");
		actions.add(quest, "quest");

		status.setForeground(BotScapeUi.MUTED);
		stepper.setForeground(BotScapeUi.GOLD);
		JPanel foot = new JPanel(new BorderLayout(8, 0));
		foot.setOpaque(false);
		foot.add(status, BorderLayout.CENTER);
		foot.add(stepper, BorderLayout.EAST);

		JPanel box = new JPanel(new BorderLayout(0, 6));
		box.setOpaque(false);
		box.add(detail, BorderLayout.NORTH);
		box.add(actions, BorderLayout.CENTER);
		box.add(foot, BorderLayout.SOUTH);
		return box;
	}

	private void openDialog(Window owner)
	{
		dialog = new JDialog(owner, "Bot Scape admin (§ closes)", java.awt.Dialog.ModalityType.MODELESS);
		dialog.setDefaultCloseOperation(JDialog.DISPOSE_ON_CLOSE);
		dialog.setContentPane(root);
		dialog.pack();
		dialog.setMinimumSize(new Dimension(560, 400));
		if (place != null)
		{
			dialog.setBounds(place);   // where it was closed
		}
		else
		{
			dialog.setLocationRelativeTo(owner);
		}
		dialog.addComponentListener(new java.awt.event.ComponentAdapter()
		{
			@Override
			public void componentMoved(java.awt.event.ComponentEvent e)
			{
				place = dialog.getBounds();
			}

			@Override
			public void componentResized(java.awt.event.ComponentEvent e)
			{
				place = dialog.getBounds();
			}
		});
		dialog.setVisible(true);
		search.requestFocusInWindow();
	}

	private void close()
	{
		if (dialog != null)
		{
			dialog.dispose();
		}
		open = null;
	}

	// --- the rows ---------------------------------------------------------------------------------------------------------

	/** Every row the server's answer gives: the picks, the quests and the commands. */
	@SuppressWarnings("unchecked")
	static List<Row> rowsOf(Map<String, Object> menu)
	{
		List<Row> out = new ArrayList<>();
		Object c = menu.get("commands");
		List<Map<String, Object>> commands = c instanceof List ? (List<Map<String, Object>>) c : new ArrayList<>();
		for (Map<String, Object> cmd : commands)
		{
			String name = String.valueOf(cmd.get("name"));
			String desc = String.valueOf(cmd.getOrDefault("desc", ""));
			List<?> picks = cmd.get("choices") instanceof List ? (List<?>) cmd.get("choices") : List.of();
			String category = PICKS.get(name);
			for (Object p : picks)
			{
				String pick = String.valueOf(p);
				String full = name + " " + pick;
				if (category != null)
				{
					String[] boss = name.equals("boss") ? bossName(pick) : null;
					String group = boss != null ? boss[1] : name.equals("wing") ? "Fractured Archive" : name.equals("spellbook") ? "Spellbooks"
						: name.equals("gear") ? "Gear sets" : "";
					String title = boss != null ? boss[0] : nice(pick) + (name.equals("wing") ? " wing" : name.equals("spellbook") ? " spellbook" : "");
					out.add(new Row(category, group, title, "::" + full, full, pick + " " + group + nicknames(title, group)));
				}
			}
			String shown = picks.isEmpty() || category != null ? desc : desc + "  Picks: " + join(picks);
			Row row = new Row(COMMANDS, String.valueOf(cmd.getOrDefault("group", "Other")), "::" + name, shown, name, "");
			row.takesArgs = !picks.isEmpty() || desc.contains("ex:") || desc.contains("<") || desc.contains("[") || desc.contains("(::");
			out.add(row);
		}
		Object q = menu.get("quests");
		for (Map<String, Object> quest : q instanceof List ? (List<Map<String, Object>>) q : new ArrayList<Map<String, Object>>())
		{
			String name = String.valueOf(quest.get("name"));
			String state = String.valueOf(quest.get("status"));
			String steps = num(quest.getOrDefault("steps", 0));
			Row row = new Row(QUESTS, "started".equals(state) ? "Started" : "done".equals(state) ? "Done" : "Not started", name,
				(steps.equals("0") ? "No steps" : steps + " steps") + "  ·  " + state, "quest active " + name.toLowerCase(Locale.ROOT), "");
			row.quest = quest;
			out.add(row);
		}
		return out;
	}

	private static String[] bossName(String pick)
	{
		String[] known = BOSS_NAMES.get(pick);
		if (known != null)
		{
			return known;
		}
		if (pick.startsWith("zulrah rotation"))
		{
			return new String[]{"Zulrah, " + pick.substring("zulrah ".length()), "Other bosses"};
		}
		return new String[]{nice(pick), "Other bosses"};
	}

	/** What players also call it. */
	private static String nicknames(String title, String group)
	{
		return (title.contains("Theatre of Blood") ? " tob" : "") + (title.contains("Chambers of Xeric") ? " cox raids" : "")
			+ (group.equals("God Wars") ? " gwd" : "") + (group.startsWith("Desert Treasure") ? " dt2" : "");
	}

	/** "west_south" -> "West south". */
	private static String nice(String pick)
	{
		String s = pick.replace('_', ' ').trim();
		return s.isEmpty() ? s : Character.toUpperCase(s.charAt(0)) + s.substring(1);
	}

	private static String join(List<?> picks)
	{
		List<String> out = new ArrayList<>();
		picks.forEach(p -> out.add(String.valueOf(p)));
		return String.join(", ", out);
	}

	/** Lower case letters and digits, one space between words: "Kree'arra" is found by "kreearra". */
	private static String plain(String s)
	{
		return s.toLowerCase(Locale.ROOT).replaceAll("['’.]", "").replaceAll("[^a-z0-9]+", " ").trim();
	}

	/** How well [row] answers the search (0 best), or -1 when it doesn't: every word typed has to be in it. */
	static int score(Row row, String find)
	{
		String want = plain(find);
		String title = plain(row.title);
		String near = title + " " + plain(row.words) + " " + plain(row.command);
		String all = near + " " + plain(row.detail);
		if (want.isEmpty())
		{
			return find.isBlank() ? 0 : -1;
		}
		for (String word : want.split(" "))
		{
			if (!all.contains(word))
			{
				return -1;
			}
		}
		return title.equals(want) || (row.command.contains(" ") && plain(row.command.substring(row.command.indexOf(' '))).equals(want)) ? 0
			: title.startsWith(want) ? 1
			: (" " + near).contains(" " + want) ? 2
			: near.contains(want) ? 3
			: Arrays.stream(want.split(" ")).allMatch(near::contains) ? 4 : 5;
	}

	/** The rows to show: the search's best first, over everything; without one, the category under its headings. */
	static List<Row> pick(List<Row> rows, String find, String category, List<String> recent, Set<String> favourites)
	{
		List<Row> out = new ArrayList<>();
		if (!find.isBlank())
		{
			for (Row r : rows)
			{
				if (score(r, find) >= 0)
				{
					out.add(r);
				}
			}
			out.sort(Comparator.<Row>comparingInt(r -> score(r, find)).thenComparingInt(r -> favourites.contains(r.command) ? 0 : 1)
				.thenComparingInt(r -> CATEGORIES.indexOf(r.category)));
			return out;
		}
		if (FAVOURITES.equals(category) || RECENT.equals(category))
		{
			for (String command : FAVOURITES.equals(category) ? new ArrayList<>(favourites) : recent)
			{
				out.add(rows.stream().filter(r -> r.command.equals(command)).findFirst()
					.orElseGet(() -> new Row(COMMANDS, "", "::" + command, "Run it again", command, "")));
			}
			return out;
		}
		List<String> order = BOSSES.equals(category) ? BOSS_GROUPS : QUESTS.equals(category) ? List.of("Started", "Not started", "Done")
			: COMMAND_GROUPS;
		List<Row> mine = new ArrayList<>();
		for (Row r : rows)
		{
			if (r.category.equals(category))
			{
				mine.add(r);
			}
		}
		mine.sort(Comparator.<Row>comparingInt(r -> order.contains(r.group) ? order.indexOf(r.group) : order.size())
			.thenComparing(r -> r.group).thenComparing(r -> plain(r.title)));
		String group = "";
		for (Row r : mine)
		{
			if (!r.group.equals(group))
			{
				group = r.group;
				out.add(new Row(category, group, group, "", null, ""));
			}
			out.add(r);
		}
		return out;
	}

	private void refill(boolean toTop)
	{
		Row keep = list.getSelectedValue();
		List<Row> shown = pick(rows, search.getText(), lastCategory, recent, favourites);
		filling = true;
		model.clear();
		model.addAll(shown);
		int select = -1;
		for (int i = 0; i < shown.size() && !toTop && keep != null; i++)
		{
			if (!shown.get(i).heading() && shown.get(i).command.equals(keep.command))
			{
				select = i;
				break;
			}
		}
		for (int i = 0; i < shown.size() && select < 0; i++)
		{
			if (!shown.get(i).heading())
			{
				select = i;
			}
		}
		if (select >= 0)
		{
			list.setSelectedIndex(select);
			list.ensureIndexIsVisible(toTop ? 0 : select);
		}
		filling = false;
		categories.repaint();
		picked();
	}

	// --- picking and running ----------------------------------------------------------------------------------------------

	private Row rowAt(Point p)
	{
		int i = list.locationToIndex(p);
		return i >= 0 && list.getCellBounds(i, i).contains(p) ? model.get(i) : null;
	}

	/** The selection moved: what it is, and its buttons. */
	private void picked()
	{
		Row row = list.getSelectedValue();
		args.setText("");
		if (row == null || row.heading())
		{
			detail.setText(!model.isEmpty() ? " " : !search.getText().isBlank() ? "Nothing found for \"" + search.getText().trim() + "\"."
				: FAVOURITES.equals(lastCategory) ? "Click the star on a row to keep it here."
				: RECENT.equals(lastCategory) ? "What you run from this menu is kept here." : " ");
			actionCards.show(actions, "none");
			return;
		}
		detail.setText("<html><b>" + html(row.title) + "</b>&nbsp;&nbsp;<font color='#a8a8a8'>" + html(row.detail) + "</font></html>");
		detail.setToolTipText("<html><body style='width:360px'>" + html(row.detail) + "</body></html>");
		go.setText(GEAR.equals(row.category) ? "Use" : BOSSES.equals(row.category) || TELEPORTS.equals(row.category) || NEW.equals(row.category)
			? "Go there" : "Run");
		actionCards.show(actions, row.quest != null ? "quest" : row.category.equals(COMMANDS) && !row.command.contains(" ") ? "command" : "go");
	}

	private void move(int by)
	{
		int i = list.getSelectedIndex();
		int step = by > 0 ? 1 : -1;
		int target = Math.max(0, Math.min(model.size() - 1, i + by));
		while (target >= 0 && target < model.size() && model.get(target).heading())
		{
			target += step;
		}
		if (target >= 0 && target < model.size())
		{
			list.setSelectedIndex(target);
			list.ensureIndexIsVisible(target > 0 && model.get(target - 1).heading() ? target - 1 : target);
		}
	}

	/** Enter: a command that needs something typed goes to its box first; everything else runs. */
	private void enter(Row row)
	{
		if (row != null && row.takesArgs && args.getText().isBlank())
		{
			args.requestFocusInWindow();
			status.setText("Type what ::" + row.command + " needs, then Enter (empty works too).");
			return;
		}
		run(row);
	}

	private void run(Row row)
	{
		if (row == null || row.heading())
		{
			status.setText("Pick something first.");
			return;
		}
		if (row.quest != null)
		{
			status.setText("Use the buttons above: they change the quest.");   // never by an Enter or a double-click
			return;
		}
		boolean typed = row.category.equals(COMMANDS) && !row.command.contains(" ");
		String text = (row.command + (typed ? " " + args.getText().trim() : "")).trim();
		if (CONFIRM.contains(text.split(" ")[0]) && JOptionPane.showConfirmDialog(dialog, "Run ::" + text + " ?", "Bot Scape admin",
			JOptionPane.OK_CANCEL_OPTION) != JOptionPane.OK_OPTION)
		{
			return;
		}
		recent.remove(text);
		recent.add(0, text);
		while (recent.size() > 25)
		{
			recent.remove(recent.size() - 1);
		}
		save("recent", recent);
		send(text);
	}

	private void quest(String prefix)
	{
		Row row = list.getSelectedValue();
		if (row == null || row.quest == null)
		{
			status.setText("Pick a quest first.");
			return;
		}
		send(prefix + String.valueOf(row.quest.get("name")).toLowerCase(Locale.ROOT));
	}

	private void star(Row row)
	{
		if (!favourites.remove(row.command))
		{
			favourites.add(row.command);
		}
		save("favourites", favourites);
		refill(false);
	}

	/** Runs the command on the server (it checks admin again), then reloads the rows; the search and selection stay. */
	private void send(String command)
	{
		String name = player.get();
		status.setText("Running ::" + command + " …");
		new Thread(() ->
		{
			String result;
			try
			{
				Object answer = Gateway.post("/players/" + Gateway.enc(name) + "/command", Map.of("text", command));
				result = answer instanceof Map && ((Map<?, ?>) answer).get("error") != null
					? String.valueOf(((Map<?, ?>) answer).get("error")) : null;
			}
			catch (Exception e)
			{
				result = "Failed: " + e.getMessage();
			}
			Map<String, Object> menu = fetch(name);
			String error = result;
			SwingUtilities.invokeLater(() ->
			{
				if (menu != null && Boolean.TRUE.equals(menu.get("admin")))
				{
					String typed = args.getText();
					show(menu);
					args.setText(typed);
				}
				status.setText(error != null ? error : "Ran ::" + command + "  (the answer is in your chat)");
			});
		}, "botscape-admin-command").start();
	}

	@SuppressWarnings("unchecked")
	void show(Map<String, Object> menu)
	{
		boolean first = rows.isEmpty();
		rows = rowsOf(menu);
		Object s = menu.get("stepper");
		stepper.setText(s instanceof Map ? "Stepper: " + ((Map<String, Object>) s).get("quest") + ", step " + num(((Map<String, Object>) s).get("step"))
			+ "/" + num(((Map<String, Object>) s).get("steps")) : " ");
		refill(first);
		if (first)
		{
			status.setText("Enter runs  ·  arrows move  ·  click a star to keep it");
		}
	}

	// --- how it looks -----------------------------------------------------------------------------------------------------

	private Component categoryCell(JList<? extends String> l, String name, int index, boolean selected, boolean focus)
	{
		boolean on = selected && search.getText().isBlank();   // a search looks through all of them
		JPanel cell = new JPanel(new BorderLayout());
		cell.setBackground(on ? ROW_SELECTED : ROW);
		cell.setBorder(BorderFactory.createEmptyBorder(0, 10, 0, 10));
		JLabel text = new JLabel(name);
		text.setForeground(on ? BotScapeUi.GOLD : Color.WHITE);
		long count = FAVOURITES.equals(name) ? favourites.size() : RECENT.equals(name) ? recent.size()
			: rows.stream().filter(r -> r.category.equals(name)).count();
		JLabel n = new JLabel(String.valueOf(count));
		n.setForeground(BotScapeUi.MUTED);
		cell.add(text, BorderLayout.CENTER);
		cell.add(n, BorderLayout.EAST);
		return cell;
	}

	private Component rowCell(JList<? extends Row> l, Row row, int index, boolean selected, boolean focus)
	{
		JPanel cell = new JPanel(new BorderLayout(8, 0));
		if (row.heading())
		{
			cell.setBackground(ColorScheme.DARK_GRAY_COLOR);
			cell.setBorder(BorderFactory.createEmptyBorder(7, 8, 4, 8));
			JLabel text = new JLabel(row.title);
			text.setForeground(BotScapeUi.GOLD);
			text.setFont(text.getFont().deriveFont(Font.BOLD));
			cell.add(text);
			return cell;
		}
		cell.setBackground(selected ? ROW_SELECTED : ROW);
		cell.setBorder(BorderFactory.createEmptyBorder(4, 8, 4, 10));
		boolean kept = favourites.contains(row.command);
		JLabel star = new JLabel(kept ? "★" : "☆");
		star.setForeground(kept ? BotScapeUi.GOLD : ColorScheme.MEDIUM_GRAY_COLOR.brighter());
		star.setPreferredSize(new Dimension(STAR_WIDTH - 12, 16));
		JLabel title = new JLabel(row.title);
		title.setForeground(row.quest == null ? Color.WHITE : row.group.equals("Done") ? DONE : row.group.equals("Started") ? STARTED : NOT_STARTED);
		title.setFont(title.getFont().deriveFont(Font.BOLD, 13f));
		JLabel sub = new JLabel(row.detail.isEmpty() ? " " : row.detail);
		sub.setForeground(BotScapeUi.MUTED);
		sub.setFont(sub.getFont().deriveFont(11f));
		JPanel text = new JPanel(new BorderLayout());
		text.setOpaque(false);
		text.setPreferredSize(new Dimension(100, 32));   // a long description is cut, never a sideways scroll bar
		text.add(title, BorderLayout.NORTH);
		text.add(sub, BorderLayout.SOUTH);
		cell.add(star, BorderLayout.WEST);
		cell.add(text, BorderLayout.CENTER);
		if (!search.getText().isBlank() || FAVOURITES.equals(lastCategory) || RECENT.equals(lastCategory))
		{
			JLabel tag = new JLabel(row.category);
			tag.setForeground(BotScapeUi.MUTED);
			tag.setFont(tag.getFont().deriveFont(11f));
			cell.add(tag, BorderLayout.EAST);
		}
		return cell;
	}

	private static JPanel strip()
	{
		JPanel p = new JPanel(new FlowLayout(FlowLayout.LEFT, 6, 0));
		p.setOpaque(false);
		return p;
	}

	private static JButton button(String text, Runnable action)
	{
		JButton b = new JButton(text);
		b.setFocusable(false);
		b.addActionListener(e -> action.run());
		return b;
	}

	private static AbstractAction action(Runnable r)
	{
		return new AbstractAction()
		{
			@Override
			public void actionPerformed(ActionEvent e)
			{
				r.run();
			}
		};
	}

	private static void key(JComponent c, int code, Runnable r)
	{
		c.getInputMap().put(KeyStroke.getKeyStroke(code, 0), "bs" + code);
		c.getActionMap().put("bs" + code, action(r));
	}

	private static void onChange(JTextField field, Runnable action)
	{
		field.getDocument().addDocumentListener(new DocumentListener()
		{
			public void insertUpdate(DocumentEvent e) { action.run(); }
			public void removeUpdate(DocumentEvent e) { action.run(); }
			public void changedUpdate(DocumentEvent e) { action.run(); }
		});
	}

	private static String html(String s)
	{
		return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;");
	}

	private static String num(Object o)
	{
		return o instanceof Number ? String.valueOf(((Number) o).intValue()) : String.valueOf(o);
	}

	// --- kept on this PC --------------------------------------------------------------------------------------------------

	private static List<String> load(String key)
	{
		List<String> out = new ArrayList<>();
		try
		{
			for (String s : PREFS.get(key, "").split("\n"))
			{
				if (!s.isBlank())
				{
					out.add(s);
				}
			}
		}
		catch (RuntimeException e)
		{
			log.debug("Bot Scape: the admin menu's {} couldn't be read", key, e);
		}
		return out;
	}

	private static void save(String key, Iterable<String> values)
	{
		try
		{
			PREFS.put(key, String.join("\n", values));
		}
		catch (RuntimeException e)
		{
			log.debug("Bot Scape: the admin menu's {} couldn't be saved", key, e);   // this visit only
		}
	}
}
